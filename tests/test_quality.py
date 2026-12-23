"""v0.2.3 对账基线，固定输入不依赖正式库及本机原始文件。"""
import json
from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import inspect
from sqlalchemy.exc import IntegrityError

from app import calendar, config, flow_v2, quality as q
from app.api import queries
from app.api.main import app
from app.flows import recompute_flow
from app.ingest import verified
from app.ingest.jobs import sync_instruments
from tests.conftest import migrate


def baseline(conn):
    """导出旧业务键和原值，按固定顺序比较，避免只看行数而漏掉同键金额漂移。"""
    # 限定投影到 0001_pg 业务列，新增可信度不属于旧账的一部分。
    columns = {"trading_calendar": "market,trade_date,is_open",
               "share_daily": "code,trade_date,source,shares",
               "nav_daily": "code,trade_date,source,nav",
               "bar": "code,freq,ts,adj,close,volume,amount,source",
               "flow_daily": "code,trade_date,method,flow,cover"}
    result = {}
    for table, fields in columns.items():
        rows = conn.exec_driver_sql(f"SELECT {fields} FROM {table} ORDER BY {fields}").all()
        result[table] = {"count": len(rows), "data": [list(map(str, row)) for row in rows]}
    return result


def seed_old(engine):
    """只在测试 schema 重建旧版结构，写入混合来源、旧行情和已算出的 v1 金额。

    两笔份额同日等值，不能相加。第二日增加 20 份，净值 3 元，账面为 60 元。
    返回全量基线供升级前后独立核对。
    """
    migrate(engine, "base")
    migrate(engine, "0001_pg")
    assert len(inspect(engine).get_table_names()) == 12
    with engine.begin() as c:
        sync_instruments(c)
        c.exec_driver_sql("""INSERT INTO trading_calendar VALUES
            ('SH','2026-01-05',1),('SH','2026-01-06',1)""")
        c.exec_driver_sql("""INSERT INTO share_daily(code,trade_date,source,shares,ingested_at) VALUES
            ('510300','2026-01-05','sse+szse',100,now()),
            ('510300','2026-01-05','sse',100,now()),
            ('510300','2026-01-06','sse',120,now())""")
        c.exec_driver_sql("""INSERT INTO nav_daily(code,trade_date,source,nav,ingested_at)
            VALUES ('510300','2026-01-06','eastmoney',3,now())""")
        c.exec_driver_sql("""INSERT INTO bar(code,freq,ts,close,volume,amount,source,ingested_at)
            VALUES ('510300','1d','2026-01-06',4,100,40000,'sina',now())""")
        c.exec_driver_sql("INSERT INTO flow_daily VALUES ('510300','2026-01-06',60,1,'v1',now())")
        return baseline(c)


def test_old(pg_engine, tmp_path):
    """独立导出旧版基线，验证同日多来源与 v1 金额完整保留。"""
    snapshot = seed_old(pg_engine)
    path = tmp_path / "baseline.json"
    path.write_text(json.dumps(snapshot))
    assert json.loads(path.read_text()) == snapshot
    assert snapshot["share_daily"]["count"] == 3
    assert snapshot["flow_daily"]["data"][0][3] == "60"


def test_upgrade_preserves_keys(pg_engine):
    """旧库两次升级，逐键确认行数金额不变，旧日历没有自动获得可信标识。"""
    before = seed_old(pg_engine)
    migrate(pg_engine, "0002_quality")
    migrate(pg_engine, "0002_quality")
    with pg_engine.connect() as c:
        assert baseline(c) == before
        assert c.exec_driver_sql("SELECT evidence FROM quality_issue WHERE reason='来源待核'").scalar_one() == "share_daily/sse+szse"
        assert c.exec_driver_sql("SELECT DISTINCT confidence FROM trading_calendar").scalar_one() == "unknown"
        assert c.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one() == "0002_quality"


DAY = "2026-01-05"


def share(c, val, batch, day=DAY, **kw):
    """构造以份计的沪市原表行，独立批次可用于复现修订或冲突。"""
    return q.observe(c, "510300", "sh", {"统计日期": day, "基金份额": val}, batch, "1", {day}, **kw)


def test_sources(pg_engine):
    """同批沪深、日线降级和旧混合标签分别入证据表，重复写入不覆盖原始行。"""
    with pg_engine.begin() as c:
        sync_instruments(c)
        for _ in range(2):
            share(c, 100, "mixed")
            q.observe(c, "159919", "sz", {"日期": DAY, "基金份额": 90}, "mixed", "2", {DAY})
        q.save(c, "510300", "份额", DAY, "sse+szse", "old", "1", {"shares": 2}, "份")
        q.observe(c, "510300", "em", {"日期": DAY, "开盘": 4, "收盘": 4, "最高": 4,
                  "最低": 4, "成交量": 1, "成交额": 400}, "fallback", "1", {DAY})
        assert c.exec_driver_sql("SELECT provider FROM source_observation ORDER BY id").scalars().all() == [
            "上交所", "深交所", "unknown", "东财行情"]
        assert q.resolve(c, "510300", "份额", DAY).raw["基金份额"] == 100


def test_conflict(pg_engine):
    """同秒乱序写入时优先交易所原件，异值先撤回，显式修订后才恢复选值。"""
    with pg_engine.begin() as c:
        sync_instruments(c)
        at = datetime.fromisoformat(DAY + "T15:20:00+08:00")
        first = share(c, 100, "a", fetched=at)
        original = q.observe(c, "510300", "sse", {"STAT_DATE": DAY, "TOT_VOL": ".01"},
                             "b", "1", {DAY}, fetched=at)
        assert q.resolve(c, "510300", "份额", DAY).id == original
        share(c, 100, "c", fetched=at)
        assert q.resolve(c, "510300", "份额", DAY).id == original
        # 相同来源没有声明修订时不能推测哪条较新；明确替换错误编号后才恢复。
        bad = share(c, 101, "d")
        assert q.resolve(c, "510300", "份额", DAY) is None
        assert not c.exec_driver_sql("SELECT 1 FROM effective_record").first()
        share(c, 100, "e", supersedes=bad)
        assert q.resolve(c, "510300", "份额", DAY).id == original
        with pytest.raises(ValueError):
            share(c, 100, "f", "2026-01-06", supersedes=first)


def test_units_and_nav(pg_engine):
    """复现原表万份与 SDK 尾差、错日净值和累计净值误用，确认无自动补齐。"""
    with pg_engine.begin() as c:
        sync_instruments(c)
        share(c, "59932387699.99999", "r")
        assert q.resolve(c, "510300", "份额", DAY) is None
        q.observe(c, "510300", "sse", {"STAT_DATE": DAY, "TOT_VOL": "5993238.77"},
                  "o", "1", {DAY})
        assert q.resolve(c, "510300", "份额", DAY).value == 59932387700
        for i, row in enumerate([{"最新-交易日": "2026-01-06", "最新-单位净值": 5},
                                 {"最新-交易日": DAY, "累计净值": 4}, {"查询日期": DAY}]):
            q.observe(c, "510300", "ths", row, "r", str(i), {DAY})
        assert q.resolve(c, "510300", "净值", DAY) is None
        assert q.resolve(c, "510300", "净值", "2026-01-06") is None


def test_calendar(pg_engine, monkeypatch):
    """模拟可信数据截止及日历下载失败，验证假期、覆盖外日期和缺失行不会被误认。"""
    import akshare
    import pandas as pd
    monkeypatch.setattr(config, "FLOW_METHOD_VERSION", "v2")
    end = date.today()
    start = end - timedelta(days=2)
    # 人工指定首尾为开市，中间为休市；均在刷新窗口内。
    monkeypatch.setattr(akshare, "calendar_trade_date_hist_sina",
                        Mock(return_value=pd.DataFrame({"trade_date": [start, end]})))
    with pg_engine.begin() as c:
        calendar.refresh_calendar(c)
        assert calendar.verified_days(c, "SH", 2, end) == [str(start), str(end)]
        with pytest.raises(ValueError):
            calendar.verified_days(c, "SH", 1, end + timedelta(days=1))
        monkeypatch.setattr(akshare, "calendar_trade_date_hist_sina", Mock(side_effect=TimeoutError))
        assert calendar.refresh_calendar(c)["approximate"]
        assert calendar.verified_days(c, "SH", 2, end) == [str(start), str(end)]
        with pytest.raises(ValueError):
            calendar.verified_days(c, "SZ", 3, end)
        c.exec_driver_sql("DELETE FROM trading_calendar WHERE trade_date=%s", (end - timedelta(days=1),))
        with pytest.raises(ValueError):
            calendar.verified_days(c, "SH", 2, end)


def test_catchup_long_break(pg_engine, monkeypatch):
    """长假跨十余个自然日，补采五日必须多查一个基期，日线降级后仍保留实际入口。"""
    monkeypatch.setattr(verified.time, "sleep", Mock())
    days = ["2025-09-26", "2025-09-29", "2025-09-30", "2025-10-09", "2025-10-10", "2025-10-13"]
    calls = []

    def request(name, args):
        """重放带缺尾的深市日表、全量新浪失败和东财降级，记录每次请求边界。"""
        calls.append((name, args))
        if name == "szse":
            rows = days[:-1] if args["start_date"] != args["end_date"] else days[-1:]
            return dict(columns=["基金代码", "日期", "基金规模(份)"],
                        data=[[code, d, 100] for code in ("159919", "159915") for d in rows])
        if name == "sina":
            raise TimeoutError()
        if name == "em":
            return dict(columns="日期 开盘 最高 最低 收盘 成交量 成交额".split(),
                        data=[[d, 4, 4, 4, 4, 100, 40000] for d in days[1:]])
        return dict(columns=["净值日期", "单位净值"], data=[[d, 3] for d in days[1:]])

    with pg_engine.begin() as c:
        sync_instruments(c)
        span = [str(date.fromisoformat(days[0]) + timedelta(days=i)) for i in range(18)]
        calendar.persist_calendar(c, "SZ", [(d, int(d in days)) for d in span], "verified")
        for _ in range(2):
            result = verified.collect(c, "catchup", 5, date.fromisoformat(days[-1]),
                                      ["159919", "159915"], request)
            assert result["rows"] == result["expected"] == 30
            assert len(result["base"]) == 2 and not result["missing"]
        assert [a["start_date"] for k, a in calls if k == "szse"] == ["20250926", "20251013"] * 2
        assert all(a["start_date"] == "20250929" for k, a in calls if k in ("nav", "em"))
        assert c.exec_driver_sql("SELECT count(*) FROM effective_record").scalar() == 32
        assert c.exec_driver_sql("SELECT DISTINCT endpoint FROM source_observation WHERE kind='日线'").scalar_one() == "em"


def test_clipped_and_stopped(pg_engine, monkeypatch):
    """模拟半年只得 86/125 日，第一次单日补查限流后不能继续请求同一来源。"""
    from app.source_check.normalize import SPAN_DAYS
    monkeypatch.setattr(verified.time, "sleep", Mock())
    dates = list(SPAN_DAYS)
    assert all((date.fromisoformat(w[-1]) - date.fromisoformat(w[0])).days <= 30
               for w in verified.windows(dates))
    # 强制复现旧的大窗响应，绕过拆窗仅限当前夹具。
    monkeypatch.setattr(verified, "windows", Mock(return_value=[dates]))
    clipped = dict(columns=["基金代码", "日期", "基金规模(份)"],
                   data=[["159919", d, 123] for d in dates[-86:]])
    with pg_engine.begin() as c:
        sync_instruments(c)
        start = date.fromisoformat(dates[0])
        end = date.fromisoformat(dates[-1])
        span = [str(start + timedelta(days=i)) for i in range((end-start).days + 1)]
        calendar.persist_calendar(c, "SZ", [(d, int(d in dates)) for d in span], "fixture")
        for _ in range(2):
            request = Mock(side_effect=[clipped, ValueError("HTTP 429")])
            # 125 个应测日中首个只作基期。39 个缺口均需列出，限流后本轮停止补查。
            result = verified.collect(c, "backfill-shares", 124, end, ["159919"], request)
            assert result["status"] == "partial" and result["rows"] == 86
            assert len(result["missing"]) == 39 and request.call_count == 2
            assert "限流" in result["errors"][0]
        assert c.exec_driver_sql("SELECT count(*) FROM effective_record").scalar_one() == 86
        assert c.exec_driver_sql("SELECT count(*) FROM quality_issue WHERE reason='缺日'").scalar_one() == 39


def prepare_series(c, values, navs, days=None):
    """为沪基建立可核对的开市日序列，None 表示源端缺失，间隔自然日明确标休市。"""
    sync_instruments(c)
    days = days or [str(date.fromisoformat(DAY) + timedelta(days=i)) for i in range(len(values))]
    dates = [str(date.fromisoformat(days[0]) + timedelta(days=i))
             for i in range((date.fromisoformat(days[-1]) - date.fromisoformat(days[0])).days + 1)]
    calendar.persist_calendar(c, "SH", [(d, int(d in days)) for d in dates], "fixture")
    for d, v, n in zip(days, values, navs, strict=True):
        if v is not None:
            share(c, v, d, d)
            q.resolve(c, "510300", "份额", d)
        if n is not None:
            q.observe(c, "510300", "nav", {"净值日期": d, "单位净值": n}, d, "1", {d})
            q.resolve(c, "510300", "净值", d)
    return days


def test_series(pg_engine):
    """长假不切断相邻关系，零值有效，缺日和未知日历不能跨越，缺净值仅影响当日。"""
    with pg_engine.begin() as c:
        days = prepare_series(c, [100,120,120,110,None,130,140], [3,3,3,3,3,3,None],
                              ["2025-09-30","2025-10-09","2025-10-10","2025-10-13",
                               "2025-10-14","2025-10-15","2025-10-16"])
        rows = flow_v2.series(c, "510300")
        assert [r["amount"] for r in rows] == [None,60,0,-30,None,None,None]
        assert rows[-1]["reason"] == "缺单位净值"
        c.exec_driver_sql("DELETE FROM trading_calendar WHERE trade_date='2025-10-01'")
        assert flow_v2.series(c, "510300")[1]["reason"] == "日历未知"


def test_split(pg_engine):
    """先标待核锁住折算日，非法比例回滚，再以确认公告恢复 30 元净申购。"""
    with pg_engine.begin() as c:
        days = prepare_series(c, [100,210], [3,3])
        args = (c, "510300", days[1], days[0], "公告1")
        assert flow_v2.register_event(*args)["510300"] == 0
        with pytest.raises(IntegrityError):
            flow_v2.register_event(*args, 0, "confirmed")
        flow_v2.register_event(*args, 2, "confirmed")
        row = flow_v2.series(c, "510300")[-1]
        assert (row["delta"], row["amount"]) == (10,30)


def test_recompute_and_rollback(pg_engine):
    """补齐中间日恢复两笔，再制造冲突撤回两日，事务回滚和多次重算均不影响 v1。"""
    with pg_engine.begin() as c:
        days = prepare_series(c, [100,None,130], [3,3,3])
        c.exec_driver_sql("INSERT INTO flow_daily VALUES ('510300','2026-01-06',5,1,'v1',now())")
        assert flow_v2.recompute(c, ["510300"])["510300"] == 0
        share(c, 110, "fix", days[1])
        q.resolve(c, "510300", "份额", days[1])
        for _ in range(2):
            assert flow_v2.recompute(c, ["510300"])["510300"] == 2
        # 保存点模拟作业在撤回之后中断，外层仍应看见两笔完整金额。
        with pytest.raises(RuntimeError), c.begin_nested():
            share(c, 109, "wrong", days[1])
            q.resolve(c, "510300", "份额", days[1])
            assert c.exec_driver_sql("SELECT sum(cover) FROM flow_daily WHERE method='v2'").scalar() == 0
            flow_v2.recompute(c, ["510300"])
            raise RuntimeError("模拟中断")
        assert c.exec_driver_sql("SELECT sum(flow) FROM flow_daily WHERE method='v2'").scalar() == 90
        assert c.exec_driver_sql("SELECT flow FROM flow_daily WHERE method='v1'").scalar_one() == 5


def test_windows_and_api(pg_engine, monkeypatch):
    """v2 混入旧版本、跨日缺值和末日无覆盖，池、明细、份额及窗口仍按交易日一致。"""
    monkeypatch.setattr(config, "FLOW_METHOD_VERSION", "v2")
    client = TestClient(app)
    assert client.get("/api/v1/pool/flow").json()["dates"] == []
    with pg_engine.begin() as c:
        days = prepare_series(c, [100000000,200000000,300000000,400000000,500000000,600000000,None],
                              [3,3,None,3,3,3,3])
        # 第一天折算后基期与次日相同，净额为零仍计作有效。
        flow_v2.register_event(c, "510300", days[1], days[0], "拆分公告", 2, "confirmed")
        recompute_flow(c, ["510300"])
        c.exec_driver_sql("INSERT INTO flow_daily VALUES ('510300','2026-01-08',500000000,1,'v1',now())")
        c.exec_driver_sql("INSERT INTO flow_daily VALUES ('510300','2025-01-01',500000000,1,'v1',now())")
        assert queries.pool_flow(c, 5)["flow"] == [None,3,3,3,None]
    pool = client.get("/api/v1/pool/flow").json()
    prefix = "/api/v1/instruments/510300/"
    item = client.get(prefix + "flow").json()
    sn = client.get(prefix + "share-nav").json()
    assert pool["dates"] == item["dates"] == sn["dates"] == days
    assert pool["flow"] == item["flow"] == [None,0,None,3,3,3,None]
    assert pool["cover"] == [0,1,0,1,1,1,0]
    assert item["today"]["value"] is None and item["yesterday"]["value"] == 3
    assert item["d5"] == {"value": 9, "days": 3, "window": 5}
    assert item["d20"]["days"] == 4
    assert sn["shareChange"][1] == 0 and sn["nav"][2] is None and sn["shareDays"] == 6
    assert client.get("/api/v1/pool").status_code == 200
    for path in ("flow","share-nav","bars"):
        assert client.get("/api/v1/instruments/000000/" + path).status_code == 404


def test_minutes(pg_engine, monkeypatch):
    """分钟单位须有声明与同频量价双重依据；缺分钟、零成交与累计快照各自处理。"""
    monkeypatch.setattr(config, "FLOW_METHOD_VERSION", "v2")
    row = dict(时间=DAY+" 09:31:00", 开盘=4, 最高=4, 最低=4, 收盘=4, 成交量=10000, 成交额=40000)
    close, payload, reason = q.minute_values(row, "份")
    assert close == 4 and payload["手"] == "100" and not reason
    assert q.minute_values(dict(row, 成交量=100), "手")[1] == payload
    assert q.minute_values(row, "手")[2] == "分钟量价不符"
    assert q.minute_values(row, "份", cumulative=True)[2] == "累计量"
    assert q.minute_values(dict(row, 成交量=0), "份")[2] == "零量非零额"
    zero = dict(row, 时间=DAY+" 09:33:00", 成交量=0, 成交额=0)
    table = dict(columns=list(row), data=[list(row.values()), list(zero.values())])
    now = q.source_time(DAY+" 09:33:05")
    with pg_engine.begin() as c:
        prepare_series(c, [100], [3])
        # 先重放无单位的现场路径，再独立提供已确认的离线样本。
        assert verified.minutes(c, ["510300"], now, Mock(return_value=table))["rows"] == 0
        assert queries.pool_minute(c)["bars"] == []
        report = verified.minutes(c, ["510300"], now, Mock(return_value=table), "份")
        assert report == dict(status="partial", rows=2, missing=1, errors=[])
        for result in (queries.pool_minute(c), queries.minute_bars(c, "510300")):
            assert [(v["t"],v["volume"]) for v in result["bars"]] == [("09:31",0.01),("09:33",0)]
        assert c.exec_driver_sql("""SELECT key_text FROM quality_issue WHERE reason='缺分钟'
                                  AND resolution IS NULL""").scalar_one().endswith("09:32:00")


def test_cli(pg_engine, monkeypatch):
    """从实际入口验证显式日期的基期和沪市原件，确保旧写入器与外网均未调用。"""
    from app.__main__ import main
    monkeypatch.setattr(config, "FLOW_METHOD_VERSION", "v2")
    monkeypatch.setattr(config, "pool_codes", Mock(return_value=["510300"]))
    monkeypatch.setattr(verified.time, "sleep", Mock())
    with pg_engine.begin() as c:
        prepare_series(c, [None,None], [None,None])
    # 两个单日响应分别代表基期和当日，原表 1.23 万份应精确转成 12300 份。
    tables = [dict(columns=["SEC_CODE","STAT_DATE","TOT_VOL"], data=[["510300",d,"1.23"]])
              for d in (DAY,"2026-01-06")]
    monkeypatch.setattr(verified, "fetch", Mock(side_effect=tables))
    assert main(["shares", "2026-01-06"]) == 0
    with pg_engine.connect() as c:
        assert c.exec_driver_sql("SELECT sum(value) FROM effective_record").scalar_one() == 24600
        assert c.exec_driver_sql("SELECT count(*) FROM share_daily").scalar_one() == 0


def test_concurrent_quotes(pg_engine, monkeypatch):
    """两个真实连接并发首写，再重放迟到、缺源时间、等时冲突与跨日快照。"""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from app import writers
    from app.ingest import jobs

    monkeypatch.setattr(config, "FLOW_METHOD_VERSION", "v2")
    with pg_engine.begin() as c:
        sync_instruments(c)
    gate = Barrier(2, timeout=10)

    def submit(stamp, price):
        """同步两个已获取连接的事务，模拟不同批次在同一标的上竞争。"""
        with pg_engine.begin() as c:
            gate.wait()
            return writers.upsert_quotes(c, [dict(code="510300", quote_time=stamp, price=price)])

    with ThreadPoolExecutor(2) as pool:
        calls = [pool.submit(submit, DAY + " " + t, p) for t,p in [("10:05:00",4),("10:00:00",3)]]
        assert calls[0].result() == 1
        assert calls[1].result() in (0,1)
    with pg_engine.begin() as c:
        for stamp in ("10:06", None, DAY+" 10:00:00", DAY+"T02:05:00Z"):
            assert writers.upsert_quotes(c, [dict(code="510300", quote_time=stamp, price=5)]) == 0
        assert queries.quote(c, "510300")["quoteTime"] == DAY+" 10:05:00"
        assert queries.quote(c, "510300")["price"] == 4
        reasons = set(c.exec_driver_sql("SELECT reason FROM quality_issue").scalars())
        assert reasons == {"行情时点无效","行情迟到","等时行情冲突"}

    # 新一日早盘时分更小，完整时间仍更新。次日迟到的昨日收盘价不能反向覆盖。
    newest = dict(code="510300", quote_time="2026-01-06 09:31:00", price=6)
    late = dict(newest, quote_time=DAY+" 15:00:00", price=1)
    monkeypatch.setattr(jobs.market, "spot_quotes", Mock(side_effect=[([newest],"eastmoney"),([late],"eastmoney")]))
    with pg_engine.connect() as c:
        assert jobs.ingest_quotes(c, ["510300"]) == dict(status="ok", rows=1)
        assert jobs.ingest_quotes(c, ["510300"]) == dict(status="partial", rows=0)
        assert queries.quote(c, "510300")["price"] == 6


def test_rehearsal(pg_engine, tmp_path, monkeypatch):
    """在一次性测试模式演练旧表备份、版本并行对账、结构回退与独立数据恢复。

    通过 PostgreSQL 二进制 COPY 保存旧版全部业务表。夹具无自增流水数据，
    结构由同一版本迁移重建，不能将这种定向演练用作正式库全量备份。
    """
    from alembic import command
    from alembic.config import Config

    before = seed_old(pg_engine)
    monkeypatch.setattr(config, "FLOW_METHOD_VERSION", "v2")
    with pg_engine.begin() as c:
        # 按外键依赖顺序导出；Alembic 版本行由迁移自身管理。
        tables = [t for t, _ in inspect(c).get_sorted_table_and_fkc_names()
                  if t and t != "alembic_version"]
        assert len(tables) == 11
        with c.connection.driver_connection.cursor() as cur:
            for table in tables:
                with cur.copy(f'COPY "{table}" TO STDOUT (FORMAT binary)') as stream:
                    (tmp_path / table).write_bytes(b"".join(stream))

    migrate(pg_engine)
    migrate(pg_engine)
    with pg_engine.begin() as c:
        assert baseline(c) == before
        days = prepare_series(c, [100,120], [None,3])
        # 同日原表与 SDK 等值，基期本身无流量。按元先核对，再检验接口的亿元舍入。
        q.observe(c, "510300", "sse", {"STAT_DATE": DAY, "TOT_VOL": "0.01"}, "direct", "1", {DAY})
        for _ in range(2):
            q.resolve(c, "510300", "份额", DAY)
            assert flow_v2.recompute(c, ["510300"]) == {"510300": 1}
            assert c.exec_driver_sql("SELECT count(*) FROM effective_record").scalar_one() == 3
            ledger = c.exec_driver_sql("""SELECT code,trade_date::text,method,flow,cover
                FROM flow_daily ORDER BY method,trade_date""").all()
            assert ledger == [("510300",days[1],"v1",60,1),
                              ("510300",days[0],"v2",None,0), ("510300",days[1],"v2",60,1)]
            pool, detail = queries.pool_flow(c), queries.flow(c, "510300")
            assert pool["dates"] == detail["dates"] == days
            assert pool["flow"] == detail["flow"] == [None,0.0]
            assert pool["cover"] == [0,1]

        # 先保全本轮新增证据，再演练仅在测试库执行的结构回退。
        with c.connection.driver_connection.cursor() as cur:
            for table in ("source_observation","quality_issue","effective_record","share_event","flow_daily"):
                with cur.copy(f'COPY "{table}" TO STDOUT (FORMAT binary)') as stream:
                    (tmp_path / ("v2-" + table)).write_bytes(b"".join(stream))
    cfg = Config("alembic.ini")
    with pg_engine.connect() as c:
        cfg.attributes["connection"] = c
        command.downgrade(cfg, "0001_pg")
        assert baseline(c) == before

    # 彻底重建测试结构，证明第二次对账来自备份文件，不依赖回退后留存的行。
    migrate(pg_engine, "base")
    migrate(pg_engine, "0001_pg")
    with pg_engine.begin() as c:
        assert c.exec_driver_sql("SELECT count(*) FROM instrument").scalar_one() == 0
        with c.connection.driver_connection.cursor() as cur:
            for table in tables:
                with cur.copy(f'COPY "{table}" FROM STDIN (FORMAT binary)') as stream:
                    stream.write((tmp_path / table).read_bytes())
        assert baseline(c) == before
        assert c.exec_driver_sql("SELECT count(*) FROM instrument").scalar_one() == len(config.pool_codes())


def test_replay_columns(pg_engine, monkeypatch):
    """按 12 月 21 日证据摘取最小字段，验证历史净值与最新净值分离、日线量纲及来源优先。"""
    monkeypatch.setattr(config, "FLOW_METHOD_VERSION", "v2")
    d = "2026-12-15"
    with pg_engine.begin() as c:
        sync_instruments(c)
        # R/4 的最新值归属 21 日，15 日只能取 R/17 当日单位净值。
        q.observe(c, "510300", "ths", {"最新-交易日":"2026-12-21", "最新-单位净值":4.0663},
                  "R", "4", {d})
        q.observe(c, "510300", "nav", {"净值日期":d, "单位净值":4.0666, "累计净值":1.8349},
                  "R", "17", {d})
        assert q.resolve(c, "510300", "净值", d).value == Decimal("4.0666")
        assert q.resolve(c, "510300", "净值", "2026-12-21") is None

        # R/13 成交量以份给出。换算为手后仍保留小数，页面仅在最后一步舍入。
        q.observe(c, "510300", "sina", dict(date=d, open=4.05, high=4.08, low=4.048,
                  close=4.065, volume=896728134, amount=3645062991), "R", "13", {d})
        daily = q.resolve(c, "510300", "日线", d)
        assert daily.factor == Decimal("0.01") and daily.payload["手"] == "8967281.34"
        assert queries.daily_bars(c, "510300")["bars"][0]["volume"] == 896.73
        assert queries._meta(c)["staleLevel"] == "unknown"
        # Z/1 与 O/6 同源同日，直接报表优先，即使先落库也不被 SDK 覆盖。
        sz = "2026-12-18"
        q.observe(c, "159919", "szse", {"日期":sz,"基金规模(份)":"21312216676.00"}, "O","6",{sz})
        q.observe(c, "159919", "sz", {"日期":sz,"基金份额":21312216676.0}, "Z","1",{sz})
        assert q.resolve(c, "159919", "份额", sz).endpoint == "szse"


def test_close_boundary(pg_engine, monkeypatch):
    """固定上海收盘前后一分钟，仅允许完整日进入日更；强制运行仍要拒绝未来日。"""
    monkeypatch.setattr(config, "pool_codes", Mock(return_value=["510300"]))
    clock = Mock(wraps=datetime)
    monkeypatch.setattr(verified, "datetime", clock)
    collect = Mock(return_value={"status":"partial"})
    monkeypatch.setattr(verified, "collect", collect)
    with pg_engine.begin() as c:
        prepare_series(c, [100,120], [3,3])
        clock.now.return_value = q.source_time("2026-01-06 14:59")
        assert verified.run(c, "update")["status"] == "skipped"
        with pytest.raises(ValueError):
            verified.run(c, "shares", "2026-01-06", force=True)
        collect.assert_not_called()

        # 收盘后只移动截至日期，净值回看天数与 catchup 自定义天数分别生效。
        clock.now.return_value = q.source_time("2026-01-06 15:00")
        verified.run(c, "update")
        assert collect.call_args.args[2:4] == (config.NAV_INCREMENT_DAYS, date(2026,1,6))
        verified.run(c, "catchup", "5")
        assert collect.call_args.args[2:4] == (5, date(2026,1,6))


def test_pool_ledger(pg_engine, monkeypatch):
    """两只同日各增 2000 万份和减 1000 万份，按净值 4 元验证汇总、覆盖和版本隔离。"""
    monkeypatch.setattr(config, "FLOW_METHOD_VERSION", "v2")
    with pg_engine.begin() as c:
        days = prepare_series(c, [1000000000,1020000000], [4,4])
        for day, amount in zip(days, [100000000,90000000], strict=True):
            q.observe(c, "510050", "sh", {"统计日期":day, "基金份额":amount}, day, "2", {day})
            q.observe(c, "510050", "nav", {"净值日期":day, "单位净值":4}, day, "3", {day})
            for kind in ("份额","净值"):
                q.resolve(c, "510050", kind, day)
        # 同日再放一条旧版本金额，既不能加入汇总，也不能产生第三只覆盖。
        c.exec_driver_sql("INSERT INTO flow_daily VALUES ('510300','2026-01-06',5,1,'v1',now())")
        flow_v2.recompute(c, ["510300","510050"])
        assert c.exec_driver_sql("SELECT flow FROM flow_daily WHERE method='v2' AND code='510300' AND cover=1").scalar_one() == 80000000
        assert queries.flow(c, "510300")["flow"] == [None,0.8]
        assert queries.flow(c, "510050")["flow"] == [None,-0.4]
        assert queries.pool_flow(c)["flow"] == [None,0.4]
        assert queries.pool_flow(c)["cover"] == [0,2]

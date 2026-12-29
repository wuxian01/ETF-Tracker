from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import inspect
from sqlalchemy.exc import IntegrityError

from app import store, writers
from app.__main__ import main
from app.api.main import app
from app.ingest import jobs
from tests.conftest import migrate


def test_no_sqlite_fallback():
    """验证连接配置缺失或不兼容时拒绝回落到 SQLite。"""
    for url in ("", "sqlite:///etf.db"):
        with pytest.raises(RuntimeError, match="DATABASE_URL"):
            store.build_engine(url)


def test_migrations(pg_engine):
    """验证空库到披露版本每个节点可重复升级，回退后仅保留版本表。"""
    migrate(pg_engine)
    tables = set(inspect(pg_engine).get_table_names())
    assert len(tables - {"alembic_version"}) == 22
    migrate(pg_engine, "base")
    assert inspect(pg_engine).get_table_names() == ["alembic_version"]
    # 逐节点重复执行，避免只检查最终表数而遗漏旧版升级路径。
    for revision, count in (("0001_pg", 11), ("0002_quality", 15),
                            ("0003_history_coverage", 18), ("0004_disclosure", 22)):
        migrate(pg_engine, revision)
        migrate(pg_engine, revision)
        assert len(inspect(pg_engine).get_table_names()) == count + 1
    assert set(inspect(pg_engine).get_table_names()) == tables


def test_rollback_and_lock(pg_engine):
    """验证异常写入可回滚，会话锁在释放前排斥其他连接。"""
    with pg_engine.connect() as a, pg_engine.connect() as b:
        with pytest.raises(IntegrityError), store.transaction(a):
            writers.upsert_calendar(a, "SH", [("2026-01-01", 0)])
            writers.upsert_navs(a, "missing", [{"trade_date": "2026-01-01", "nav": 1}], "em", "1")
        assert not store.query(b, "SELECT * FROM trading_calendar").all()
        with store.collection_lock(a) as first:
            with store.collection_lock(b) as second:
                assert first and not second
        with store.collection_lock(b) as acquired:
            assert acquired


def test_raw_and_log(pg_engine):
    """验证代码为空的同批原始文件重复登记时仅保留最新路径。"""
    with pg_engine.connect() as conn:
        for version in ("old", "new"):
            with store.transaction(conn):
                writers.record_raw(conn, "1", "shares", None, version, "hash", 2)
        assert conn.exec_driver_sql("SELECT path FROM raw_file").all() == [("new",)]


def test_failure_log(pg_engine, monkeypatch):
    """模拟份额采集失败，确认新连接能读取已提交的失败状态。"""
    def broken(*args):
        """模拟上游请求抛出异常以触发失败日志。"""
        raise ValueError("fixture")

    monkeypatch.setattr(jobs.shares_adapter, "fetch_shares_for", broken)
    with pg_engine.connect() as conn:
        assert jobs.ingest_shares(conn, "2026-01-05")["status"] == "failed"
    with pg_engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT status FROM ingest_run").scalar_one() == "failed"


def test_api_and_cli(pg_engine, monkeypatch):
    """用离线样本联测命令行补采与看板接口，核对重复执行、缺口和单位。"""
    from app import calendar
    from app.adapters import market, shares

    codes = ["510300", "159919"]
    today = date.today()
    days = [(today - timedelta(days=i)).isoformat() for i in (2, 1, 0)]

    def calendar_fixture(conn):
        """将样本连续三日标为开市日，让测试结果不受周末影响。"""
        with store.transaction(conn):
            writers.upsert_calendar(conn, "SH", [(d, 1) for d in days])
        return {"days": 3}

    monkeypatch.setattr(calendar, "refresh_calendar", calendar_fixture)
    # 只采集两只样本，覆盖沪深两种市场。
    monkeypatch.setattr(jobs.config, "pool_codes", lambda: codes)
    # 离线测试无需等待真实接口的请求间隔。
    monkeypatch.setattr(market, "throttle", lambda: None)
    # 用固定价格和匹配的成交量额构造有效日线。
    monkeypatch.setattr(market, "daily_bars", lambda code: (
        [dict(ts=d, open=4, high=4, low=4, close=4, volume=10000, amount=4000000)
         for d in days], "fixture"))
    # 固定净值，使申赎金额仅随份额差变化。
    monkeypatch.setattr(shares, "nav_history", lambda *args: [dict(trade_date=d, nav=4) for d in days])

    def fetch(pool, day, check):
        """构造逐日递增的份额，并为深市基金保留一个交易日缺口。"""
        assert check(day)
        data = [(c, dict(trade_date=day, shares=100000000 + 20000000 * days.index(day)))
                for c in pool if c != "159919" or day != days[1]]
        return data, "fixture", None

    monkeypatch.setattr(shares, "fetch_shares_for", fetch)
    client = TestClient(app)

    def get(path):
        """请求指定接口并断言成功，返回解析后的 JSON。"""
        response = client.get("/api/v1/" + path)
        assert response.status_code == 200, response.text
        return response.json()

    assert client.get("/").status_code == 200
    assert get("pool/volume")["dates"] == []
    assert get("meta")["asOf"] is None
    assert main(["init"]) == 0
    assert len(get("pool")["items"]) == 23
    for _ in range(2):
        assert main(["catchup", "3"]) == 0
    with pg_engine.begin() as conn:
        assert conn.exec_driver_sql("SELECT count(*) FROM share_daily").scalar() == 5
        assert conn.exec_driver_sql("SELECT max(flow) FROM flow_daily").scalar() == Decimal("80000000")
        writers.upsert_bars(conn, "510300", "1m", [
            dict(ts=days[-1] + " 09:31", close=4, volume=10000, amount=4000000)], "fixture")
        writers.upsert_quotes(conn, [dict(code="510300", price=4.1234)])
    assert get("meta")["asOf"] == days[-1]
    assert get("pool/volume")["amount"] == [0.08] * 3
    assert get("pool/flow")["flow"] == [0.8, 0.8]
    assert get("pool/minute")["bars"][0]["t"] == "09:31"
    assert get("instruments/510300/minute")["bars"][0]["price"] == 4
    assert get("instruments/510300/flow")["flow"] == [None, 0.8, 0.8]
    assert get("instruments/159919/flow")["flow"] == [None, None]
    assert get("instruments/510300/share-nav")["nav"] == [4, 4, 4]
    assert get("instruments/510300/bars")["dates"] == days
    assert next(item["price"] for item in get("quotes")["items"] if item["code"] == "510300") == 4.1234
    assert get("runs")["items"][0]["status"] == "ok"
    assert len(get("pool")["items"]) == 23


def test_concurrent_revision(pg_engine):
    """两个独立连接同时写同一业务键，不能产生重复行。"""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    gate = Barrier(2)
    with pg_engine.connect() as conn:
        jobs.sync_instruments(conn)

    def write(shares):
        """使用独立连接并发写入同一业务键以检验唯一约束。"""
        with pg_engine.begin() as conn:
            conn.exec_driver_sql("SET LOCAL lock_timeout = '5s'")
            gate.wait(timeout=5)
            writers.upsert_shares(conn, "510300", [{"trade_date": "2026-01-05", "shares": shares}],
                                  "sse", str(shares))

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(write, [100, 200]))
    with pg_engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT shares FROM share_daily").scalar_one() in (100, 200)

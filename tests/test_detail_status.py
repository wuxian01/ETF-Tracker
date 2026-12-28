"""v0.4.1 隔离验收。冻结序列与当前状态分别使用不可变和实时库手工输入。"""
import json
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import event

from app.api.main import app
from app.ingest.jobs import sync_instruments
from app import calendar
from tests.test_query_statistics import fixture, publish, D, END

CLIENT = TestClient(app)


def query(path, **params):
    """读取 v2 路径并断言成功，错误场景直接使用 CLIENT 检查状态码。"""
    response = CLIENT.get("/api/v2/" + path, params=params)
    assert response.status_code == 200, response.text
    return response.json()


def seed_status(conn, count=4):
    """将当前池缩成 4/23 只并冻结近四日可信日历；两种日志含未结束任务。"""
    sync_instruments(conn)
    codes = conn.exec_driver_sql("SELECT code FROM instrument WHERE in_pool=1 ORDER BY code LIMIT %s",
                                (count,)).scalars().all()
    conn.exec_driver_sql("UPDATE instrument SET in_pool=0 WHERE NOT(code=ANY(%s))", (codes,))
    end = conn.exec_driver_sql("SELECT ((transaction_timestamp() AT TIME ZONE 'Asia/Shanghai')-interval '15 hours')::date").scalar_one()
    for market in ("SH", "SZ"):
        calendar.persist_calendar(conn, market, [(str(end-timedelta(days=i)), 1) for i in range(4)], "fixture")
    conn.exec_driver_sql("""INSERT INTO ingest_run(job,target_date,source,status,rows,batch_id,started_at)
        VALUES ('daily',%s,'fixture','running',NULL,'b1',now()),
               ('shares',%s,'fixture','failed',0,'b2',now())""", (end,end))
    return codes, end


def test_catalogue(pg_engine):
    """目录无数据为空；插入较新头部后原游标仍能完整取回剩余旧批次。"""
    assert query("snapshots") == dict(items=[], nextCursor=None)
    old = publish(pg_engine, fixture(old=True))
    head = publish(pg_engine, fixture())
    first = query("snapshots", limit=1)
    assert first["items"][0]["snapshotId"] == head
    data = fixture(23)
    publish(pg_engine, data)
    tail = query("snapshots", limit=1, cursor=first["nextCursor"])
    assert [r["snapshotId"] for r in tail["items"]] == [old]
    assert tail["nextCursor"] is None
    for cursor in ("bad", "", "WzFd"):
        assert CLIENT.get("/api/v2/snapshots", params=dict(cursor=cursor)).status_code == 422


def test_series_contract(pg_engine):
    """同批每日贡献原值相等，退出日和未知日历不被填零；旧格式只降级相关指标。"""
    ident = publish(pg_engine, fixture())
    for code in ("510000", "510001", "510003"):
        data = query("instruments/"+code+"/series", start=D, end=END, snapshotId=ident)
        for day in data["items"]:
            single = query("instruments/"+code, date=day["date"], snapshotId=ident)
            assert day["item"] == single["item"]
        assert data["items"][1]["denominatorKnown"] is (code == "510000")
        if code == "510000":
            assert data["items"][1]["status"] == "outside_scope"
    first = query("instruments/510000/series", start=D, end=D, snapshotId=ident)
    assert first["totals"]["netFlow"]["amount"] == "30"
    assert first["totals"]["netFlow"]["effectiveCount"] == 1
    missing = query("instruments/510003/series", start=D, end=D, snapshotId=ident)
    assert missing["totals"]["netFlow"]["amount"] is None
    legacy = publish(pg_engine, fixture(old=True))
    assert query("instruments/510000/series", start=D,end=D,snapshotId=legacy)["totals"]["netFlow"]["amount"] is None
    for params in (dict(start=END,end=D), dict(start="2023-01-01",end=END),
                   dict(start=D,end=END,method="v1"),dict(start=D,end=END,snapshotId="")):
        assert CLIENT.get("/api/v2/instruments/510000/series",params=params).status_code == 422
    assert CLIENT.get("/api/v2/instruments/unknown/series",params=dict(start=D,end=D)).status_code == 404


def test_visibility_and_closed(pg_engine):
    """新增未来成分或公告不提前改变历史行；确认休市、免测日和范围外不计应测日数。"""
    data = fixture()
    for key in ("calendar","calendar_base"):
        data["plan"][key]["SH"][END] = "closed"
    first = publish(pg_engine, data)
    before = query("instruments/510001/series",start=D,end=END,snapshotId=first)
    assert before["items"][1]["status"] == "closed"
    assert before["totals"]["netFlow"]["expectedCount"] == 1
    data["plan"]["facts"].append(dict(kind="pool",code="510001",value="out",visible="2026-01-08",
                                     start=D,end=None,source="future"))
    second = publish(pg_engine, data)
    after = query("instruments/510001/series",start=D,end=END,snapshotId=second)
    assert after["items"] == before["items"]
    for fact in data["plan"]["facts"]:
        if fact["code"] == "510002":
            fact["visible"] = "2026-01-08"
    ident = publish(pg_engine, data)
    assert CLIENT.get("/api/v2/instruments/510002/series",params=dict(start=D,end=END,snapshotId=ident)).status_code == 404


def test_status_and_cost(pg_engine):
    """4/23 只当前状态读库次数恒定；任务窗口计数与未结束时间不受单条成功影响。"""
    for count in (4,23):
        with pg_engine.begin() as conn:
            conn.exec_driver_sql("TRUNCATE ingest_run")
            codes, end = seed_status(conn, count)
        statements = []
        def record(conn, cursor, statement, parameters, context, many):
            """记录一次 HTTP 响应内实际发出的 SQL，防止未来引入逐基金查询。"""
            statements.append(statement)
        event.listen(pg_engine,"before_cursor_execute",record)
        try:
            data = query("data-status",limit=1)
        finally:
            event.remove(pg_engine,"before_cursor_execute",record)
        assert len(data["items"]) == count*4
        assert data["counts"] == {"unknown":count*4}
        assert data["runCounts"] == dict(Counter(r["status"] for r in data["runs"]))
        assert data["runs"][0]["finished_at"] is None
        assert len(statements) == 6
        print("status-cost",count,len(statements),len(json.dumps(data)))
    assert query("data-status",limit=2)["runCounts"] == {"failed":1,"running":1}


def test_freshness(pg_engine):
    """一只基金日线更新不能代表份额完整；闭市和缺日历独立决定应有日与滞后。"""
    from app.api.data_status import freshness
    end=date(2026,1,7)
    axis={"2026-01-04":1,"2026-01-05":1,"2026-01-06":0,"2026-01-07":1}
    assert freshness(axis,"2026-01-05",end)["lagDays"] == 1
    assert freshness(axis,"2026-01-07",end)["status"] == "fresh"
    assert freshness(axis,None,end)["status"] == "unknown"
    del axis["2026-01-06"]
    assert freshness(axis,"2026-01-05",end)["lagDays"] is None


def test_empty_and_errors(pg_engine):
    """空库仍可返回检查时点和空任务；参数错误和无可用批次具有明确区别。"""
    assert query("data-status")["items"] == []
    assert query("instruments/510000/series",start=D,end=END)["status"] == "no_data"
    for path in ("snapshots?limit=0","data-status?limit=101","snapshots?foo=1",
                 "data-status?limit=2&limit=3","instruments/x/series?start=bad&end=bad"):
        assert CLIENT.get("/api/v2/"+path).status_code == 422


def test_live_fields_and_export(pg_engine):
    """真实有效记录中日线和份额最新、净值滞后一日，成交额独立，导出接口供浏览器复核。"""
    from app import quality
    from tests.test_quality import prepare_series
    with pg_engine.begin() as conn:
        _, end = seed_status(conn, 23)
        days=[str(end-timedelta(days=1)),str(end)]
        prepare_series(conn,[100,120],[3,None],days)
        raw=dict(日期=days[-1],开盘=3,收盘=3,最高=3,最低=3,成交量=100,成交额=30000)
        quality.observe(conn,"510300","em",raw,"detail-fixture","1",{days[-1]})
        quality.resolve(conn,"510300","日线",days[-1])
    data=query("data-status")
    fields={r["field"]:r for r in data["items"] if r["code"]=="510300"}
    assert fields["日线"]["status"]==fields["份额"]["status"]==fields["成交额"]["status"]=="fresh"
    assert fields["净值"]["lagDays"]==1
    assert data["checkedAt"].endswith("+08:00")
    assert data["runs"][0]["started_at"].endswith("+08:00")
    payload=fixture()
    ident=publish(pg_engine,payload)
    params=dict(snapshotId=ident,start=D,end=END)
    series=query("instruments/510000/series",**params)
    directory=query("snapshots")
    summary=query("summary",date=D,snapshotId=ident)
    destination=Path("/tmp/etf041-contract")
    destination.mkdir(exist_ok=True)
    (destination/"data.json").write_text(json.dumps(dict(catalogue=directory,series=series,
        summary=summary,live=data,single=query("instruments/510000",date=D,snapshotId=ident))),encoding="utf-8")


def test_series_read_cost(pg_engine):
    """对相同单只和区间扩大冻结池，数据库仍只读取指定批次，记录 payload 大小和执行计划。"""
    for count in (4,23):
        ident=publish(pg_engine,fixture(count))
        statements=[]
        def record(conn,cursor,statement,parameters,context,many):
            """保存真实执行语句和参数，用于确认没有逐日、逐只查询。"""
            statements.append((statement,parameters))
        event.listen(pg_engine,"before_cursor_execute",record)
        try:
            data=query("instruments/510000/series",start=D,end=END,snapshotId=ident)
        finally:
            event.remove(pg_engine,"before_cursor_execute",record)
        assert len(statements)==3
        with pg_engine.connect() as conn:
            sql,params=statements[-1]
            explain=conn.exec_driver_sql("EXPLAIN "+sql,params).scalars().all()
            size=conn.exec_driver_sql("SELECT octet_length(payload::text) FROM history_snapshot WHERE digest=%s",(ident,)).scalar_one()
        print("series-cost",count,len(statements),len(data["items"]),size,explain)


def test_legacy_field_reconciliation(pg_engine, monkeypatch):
    """同一套有效观测同时服务旧页和冻结序列，按旧页展示精度核对份额、净值和两种金额。"""
    from decimal import Decimal
    from app import config, quality, flow_v2
    from app.backfill import plan, report
    from tests.test_quality import prepare_series
    monkeypatch.setattr(config,"FLOW_METHOD_VERSION","v2")
    with pg_engine.begin() as conn:
        end=conn.exec_driver_sql("SELECT ((transaction_timestamp() AT TIME ZONE 'Asia/Shanghai')-interval '15 hours')::date").scalar_one()
        days=[str(end-timedelta(days=1)),str(end)]
        prepare_series(conn,[100000000,200000000],[3,3],days)
        raw=dict(日期=days[-1],开盘=3,收盘=3,最高=3,最低=3,成交量=1000000,成交额=300000000)
        quality.observe(conn,"510300","em",raw,"legacy-reconcile","1",{days[-1]})
        quality.resolve(conn,"510300","日线",days[-1])
        flow_v2.recompute(conn,["510300"])
        facts=[dict(kind=kind,code="510300",value=value,start=days[0],end=None,
                    visible=days[0],source="fixture") for kind,value in (("pool","track"),("listing","listed"))]
        plan_id,_=plan.create(conn,days[-1],days[-1],facts,["510300"])
        ident,_=report.freeze(conn,plan_id)
    current=query("instruments/510300/series",start=days[-1],end=days[-1],snapshotId=ident)["items"][0]["item"]
    share=CLIENT.get("/api/v1/instruments/510300/share-nav").json()
    old_flow=CLIENT.get("/api/v1/instruments/510300/flow").json()
    bars=CLIENT.get("/api/v1/instruments/510300/bars").json()
    assert float(Decimal(current["shares"])/100000000)==share["shares"][-1]==2
    assert float(Decimal(current["nav"]))==share["nav"][-1]==3
    assert float(Decimal(current["netFlow"])/100000000)==old_flow["today"]["value"]==3
    assert float(Decimal(current["turnover"])/100000000)==bars["bars"][-1]["amount"]==3

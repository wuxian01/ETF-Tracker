"""隔离 PostgreSQL 查询验收。金额来自手工数据，期望值独立于计算服务。"""
import json
from fastapi.testclient import TestClient
from app.api.main import app
from app.backfill.plan import digest

D = "2026-01-06"
BASE = "2026-01-05"
END = "2026-01-07"


def fixture(count=4, old=False):
    """构造可手算的完整批次。首只折算、第二只赎回、第三只真实零、其余缺基期。"""
    pool, facts, values = [], [], []
    def fact(kind, code, value, visible=BASE, end=None):
        """以相同起点登记区间事实，允许安排未来才公开的资料。"""
        facts.append(dict(kind=kind, code=code, value=value, visible=visible,
                          start=BASE, end=end, source="fixture"))

    fact("roster", "*", "complete")
    for i in range(count):
        code = str(510000 + i)
        pool.append(dict(code=code, market="SH", listed_date=BASE, in_pool="1"))
        fact("pool", code, "track", end=END if i==0 else None)
        fact("listing", code, "listed")
        for day, kind, value in [(BASE,"份额",100),(D,"份额",[210,90,100][i%3]),(D,"净值",3),(D,"日线",2)]:
            if i>=3 and day==BASE:
                continue
            row=dict(code=code,day=day,kind=kind,value=str(value),digest=code+day,batch="1")
            if kind=="日线" and not old:
                row["amount"]="300"
            values.append(row)
    calendar={"SH":{BASE:"open", D:"open", END:"unknown"}}
    plan=dict(method="v2",start=D,end=END,pool=pool,full_codes=[p["code"] for p in pool],
              calendar=calendar,facts=facts)
    event=dict(code=pool[0]["code"],day=D,ratio="2",status="confirmed",reference="fixture")
    if not old:
        plan["calendar_base"]=calendar
        event["announced"]=D
    return dict(plan=plan,values=values,events=[event],issues=[],flows=[])


def publish(engine, payload):
    """把内容作为独立批次提交，使后续 HTTP 请求可在新只读事务中按摘要定位。"""
    ident=digest(payload)
    with engine.begin() as conn:
        conn.exec_driver_sql("INSERT INTO history_plan(id,definition,baseline) VALUES (%s,%s,'[]')",
                             (ident,json.dumps(payload["plan"])))
        conn.exec_driver_sql("INSERT INTO history_snapshot(digest,plan,payload) VALUES (%s,%s,%s)",
                             (ident,ident,json.dumps(payload)))
    return ident


def test_queries(pg_engine):
    """检查真实事务中的零额、折算、覆盖、旧格式与跨页一致性，逐键防止正负抵消。"""
    client=TestClient(app,base_url="http://testserver/api/v2/")
    assert client.get("summary").json()["status"]=="no_data"
    original=fixture()
    ident=publish(pg_engine,original)
    params=dict(date=D,snapshotId=ident)
    summary=client.get("summary",params=params).json()
    assert summary["netFlow"]==dict(amount="0",effectiveCount=3,expectedCount=4,coverageRate=.75,status="partial")
    assert summary["turnover"]["amount"]=="1200"
    page=client.get("instruments",params=dict(params,limit=2)).json()
    assert [r["netFlow"] for r in page["items"]]==["30","-30"]
    detail=client.get("instruments/510000",params=params).json()["item"]
    assert detail==page["items"][0] and detail["ratio"]=="2" and detail["previousDate"]==BASE

    # 翻页期间发布旧格式的另一批，指向旧编号的续页必须仍给出真实零和缺基期。
    legacy=publish(pg_engine,fixture(old=True))
    next_params=dict(params,cursor=page["nextCursor"])
    tail=client.get("instruments",params=next_params).json()
    assert [r["netFlow"] for r in tail["items"]]==["0",None] and tail["nextCursor"] is None
    assert [r["code"] for r in page["items"]+tail["items"]]==[str(510000+i) for i in range(4)]
    old=client.get("summary",params=dict(date=D,snapshotId=legacy)).json()
    assert old["turnover"]["amount"] is None and old["netFlow"]["amount"]=="-30"
    for mismatch in [dict(scope="current"),dict(snapshotId=legacy),dict(date=END)]:
        assert client.get("instruments",params=next_params|mismatch).status_code==422
    stats=client.get("statistics",params=dict(start=D,end=END,snapshotId=ident)).json()["items"]
    assert stats[0]["netFlow"]==summary["netFlow"] and stats[1]["status"]=="unknown"
    assert client.get("instruments/510000",params=dict(date=END,snapshotId=ident)).json()["status"]=="outside_scope"


def test_future_and_bounds(pg_engine):
    """前后两批仅相差未来证据，过去的金额、标签和成员均须保持一致。"""
    client=TestClient(app,base_url="http://testserver/api/v2/")
    payload=fixture()
    first=publish(pg_engine,payload)
    payload["events"].append(dict(code="510001",day=D,ratio="7",status="confirmed",announced=END,reference="future"))
    payload["plan"]["facts"].append(dict(kind="pool",code="510001",value="out",start=D,end=None,visible=END,source="future"))
    second=publish(pg_engine,payload)
    for path,field in [("summary","netFlow"),("instruments","items"),("instruments/510001","item")]:
        assert client.get(path,params=dict(date=D,snapshotId=first)).json()[field]==client.get(
            path,params=dict(date=D,snapshotId=second)).json()[field]
    for path in ["summary?scope=bad","summary?method=v1","summary?date=bad","summary?date=2999-01-01",
                 "statistics?start="+END+"&end="+D,"statistics?start=2023-01-01&end="+D,
                 "instruments?limit=0","instruments?limit=101","instruments?cursor=x",
                 "instruments?cursor=bad&snapshotId="+first,"summary?date="+BASE+"&snapshotId="+first]:
        assert client.get(path).status_code==422,path
    assert client.get("instruments/unknown?date="+D).status_code==404
    assert client.get("summary?snapshotId=unknown").status_code==404


def test_query_cost(pg_engine):
    """以相同日期的 4 与 23 只批次实测 SQL 条数、响应行、冻结体积、耗时及执行计划。"""
    from sqlalchemy import event
    from time import perf_counter
    client=TestClient(app,base_url="http://testserver/api/v2/")
    for count in (4,23):
        ident=publish(pg_engine,fixture(count))
        statements=[]
        def record(conn,cursor,statement,parameters,context,many):
            """记录此次 HTTP 查询实际发出的 SQL，供执行计划与逐只读取回归检查。"""
            statements.append((statement,parameters))
        event.listen(pg_engine,"before_cursor_execute",record)
        start=perf_counter()
        try:
            rows=client.get("instruments",params=dict(date=D,snapshotId=ident)).json()["items"]
        finally:
            event.remove(pg_engine,"before_cursor_execute",record)
        elapsed=perf_counter()-start
        with pg_engine.connect() as conn:
            size=conn.exec_driver_sql("SELECT octet_length(payload::text) FROM history_snapshot WHERE digest=%s",(ident,)).scalar_one()
            sql,args=statements[-1]
            explain=conn.exec_driver_sql("EXPLAIN "+sql,args).scalars().all()
        print(count,len(statements),len(rows),size,round(elapsed*1000,2),explain)
        assert len(rows)==count and len(statements)==3


def test_freeze_entry(pg_engine):
    """从采集观测、公告和历史计划生成实际快照，验证格式升级和明确指定样本的金额。"""
    from app import flow_v2, quality
    from app.backfill import plan, report
    from tests.test_backfill import fact
    from tests.test_quality import prepare_series
    with pg_engine.begin() as conn:
        prepare_series(conn,[100,210],[3,3],[BASE,D])
        raw=dict(日期=D,开盘=3,收盘=3,最高=3,最低=3,成交量=100,成交额=30000)
        quality.observe(conn,"510300","em",raw,"fixture","1",{D})
        quality.resolve(conn,"510300","日线",D)
        flow_v2.register_event(conn,"510300",D,BASE,"公告",2,"confirmed")
        facts=[fact("pool","510300","track"),fact("listing","510300","listed")]
        for row in facts:
            row["visible"]=BASE
        plan_id,_=plan.create(conn,D,D,facts,["510300"])
        ident,payload=report.freeze(conn,plan_id)
        assert report.freeze(conn,plan_id)[0]==ident and payload["format_version"]==2
    response=TestClient(app).get("/api/v2/summary",params=dict(snapshotId=ident,date=D)).json()
    assert response["sampleScope"]=="sample" and response["netFlow"]["expectedCount"] is None
    from decimal import Decimal
    assert Decimal(response["netFlow"]["amount"])==30
    assert Decimal(response["turnover"]["amount"])==30000


def test_calendar_scope(pg_engine):
    """核对休市、完整空观察池和未知名单，验证默认日期落到已核实开市日。"""
    payload=fixture()
    for axis in ("calendar","calendar_base"):
        payload["plan"][axis]["SH"][END]="closed"
    ident=publish(pg_engine,payload)
    client=TestClient(app,base_url="http://testserver/api/v2/")
    assert client.get("summary").json()["date"]==D
    assert client.get("summary",params=dict(date=END)).json()["status"]=="closed"
    stats=client.get("statistics",params=dict(start=D,end=END)).json()["items"]
    assert [r["date"] for r in stats]==[D]
    empty=client.get("summary",params=dict(date=D,scope="observe")).json()["netFlow"]
    assert empty["status"]=="not_applicable" and empty["expectedCount"]==0
    payload["plan"]["facts"][0]["value"]="partial"
    ident=publish(pg_engine,payload)
    metric=client.get("summary",params=dict(date=D,snapshotId=ident)).json()["netFlow"]
    assert metric["amount"]=="0" and metric["coverageRate"] is metric["expectedCount"] is None


def test_visible_index_and_registration(pg_engine):
    """未来才披露的指数映射和代码不可提前展示。当前池回溯单独标明，历史观察池按日入选。"""
    payload=fixture()
    facts=payload["plan"]["facts"]
    for row in facts:
        if row["code"]=="510002":
            row["visible"]=END
        if row["code"]=="510001" and row["kind"]=="pool":
            row["value"]="observe"
    facts.append(dict(kind="index",code="510001",value="000300",start=BASE,end=None,visible=END,source="公告"))
    publish(pg_engine,payload)
    client=TestClient(app,base_url="http://testserver/api/v2/")
    assert client.get("instruments/510002",params=dict(date=D)).status_code==404
    before=client.get("instruments",params=dict(date=D,scope="observe")).json()["items"]
    assert [(r["code"],r["index"]) for r in before]==[("510001",[])]
    after=client.get("instruments/510001",params=dict(date=END,scope="observe")).json()["item"]
    assert after["index"]==["000300"]
    current=client.get("instruments",params=dict(date=D,scope="current")).json()
    assert current["scopeLabel"]=="以该批当前池回溯" and len(current["items"])==4

"""隔离验证历史计划、断点和报告，所有采集响应均为手工可核的固定表。"""
import json
from decimal import Decimal
from unittest.mock import Mock

import pytest

from app.backfill import plan, runner, report
from app.backfill.__main__ import main
from app.ingest.jobs import sync_instruments
from tests.test_quality import prepare_series

DAYS = ["2026-01-05","2026-01-06","2026-01-07"]


def fact(kind,code,value,start=DAYS[0],end=None):
    """生成有生效区间与出处的测试证据；右边界为退出当天。"""
    return dict(kind=kind,code=code,value=value,start=start,end=end,source="fixture",visible=DAYS[-1])


def setup_pool(c):
    """初始化 23 只并提供两市三个交易日，两只沪市样本可用于净额手算。"""
    sync_instruments(c)
    return [fact("calendar",m,"open",end="2026-01-08") for m in ("SH","SZ")]+[
        fact("listing",code,"listed") for code in ("510300","510050","159919")]


def test_plan(pg_engine):
    """冻结 23 只基线，检查单日共享请求、区间预算、证据冲突与首日基期。"""
    with pg_engine.begin() as c:
        facts = setup_pool(c)
        c.exec_driver_sql("INSERT INTO flow_daily VALUES ('510300','2026-01-06',3,1,'v1',now())")
        ident,estimate = plan.create(c,DAYS[1],DAYS[2],facts)
        frozen,baseline = c.exec_driver_sql("SELECT definition,baseline FROM history_plan").one()
        assert len(frozen["pool"])==23 and baseline[0]["flow"]=="3"
        assert estimate["upper"]["sse"]==3 and estimate["upper"]["szse"]==4
        assert frozen["calendar"]["SH"][DAYS[0]]=="open"
        assert plan.create(c,DAYS[1],DAYS[2],facts)[0]==ident
        facts += [fact("index","510300","000300",end=DAYS[1]),fact("index","510300","000016",DAYS[1])]
        assert plan.applicable(facts,"index","510300",DAYS[1])=={"000016"}
        facts += [fact("calendar","SZ","closed",DAYS[1],DAYS[2])]
        assert plan.calendar_axis(c,"SZ",DAYS[1],DAYS[2],facts)[DAYS[1]]=="unknown"


def test_resume(pg_engine):
    """首日请求因限流暂停，再次恢复时模拟断电，第三次只重取未提交的分片。"""
    with pg_engine.begin() as c:
        ident,_ = plan.create(c,DAYS[1],DAYS[2],setup_pool(c),["510300"],["份额"],1)
    def request(source,args):
        """从请求的日期生成沪市万份原表，用于检查同一日期的有效键只有一个。"""
        d = args["date_string"]
        return dict(columns=["SEC_CODE","STAT_DATE","TOT_VOL"],data=[["510300",d[:4]+"-"+d[4:6]+"-"+d[6:],"1.25"]])
    with pg_engine.connect() as c:
        assert runner.execute(c,ident,Mock(side_effect=ValueError("HTTP 429")))["stopped"]==["上交所"]
        with pytest.raises(KeyboardInterrupt):
            runner.execute(c,ident,Mock(side_effect=KeyboardInterrupt))
        for remaining in (2,1,0):
            assert runner.execute(c,ident,request,pause=Mock())["remaining"]==remaining
        assert runner.execute(c,ident,request)["calls"]==0
        assert c.exec_driver_sql("SELECT sum(value) FROM effective_record").scalar_one()==37500


def test_report(pg_engine,tmp_path):
    """跨区间首日使用基期；两个抵消差异分别列出，重放冻结文件不受后续改库影响。"""
    with pg_engine.begin() as c:
        facts = setup_pool(c)+[fact("roster","*","complete"),fact("pool","510300","track"),
                               fact("pool","510050","track",end=DAYS[2]),
                               fact("pool","510050","observe",DAYS[2])]
        prepare_series(c,[100,120,120],[3,3,3])
        ident,_ = plan.create(c,DAYS[1],DAYS[2],facts,["510300","510050"])
        definition = c.exec_driver_sql("SELECT definition FROM history_plan").scalar_one()
        runner.calculate(c,definition)
        _,original = report.freeze(c,ident)
        assert not report.analyse(original)["differences"]
        # 修改持久化的计算结果，独立复算仍按冻结证据计算 60 元及真实零额。
        c.exec_driver_sql("UPDATE flow_daily SET flow=flow+1 WHERE method='v2' AND trade_date=%s",(DAYS[1],))
        c.exec_driver_sql("UPDATE flow_daily SET flow=flow-1 WHERE method='v2' AND trade_date=%s",(DAYS[2],))
        _,payload = report.freeze(c,ident)
        tables = report.analyse(payload)
        assert len(tables["differences"])==2
        assert [r[6:8] for r in tables["daily"] if r[1]=="track"]==[(1,Decimal(60)),(1,Decimal(0))]
        assert [r[5] for r in tables["daily"] if r[1]=="observe"]==[0,1]
        dest = report.export(payload,tmp_path)
        assert main(["report","--input",str(dest/"input.json"),"--output",str(tmp_path)])==str(dest)
        assert json.loads((dest/"input.json").read_text())==payload


def test_sources(pg_engine):
    """回放深市漏尾、错日净值、指数缺日和新浪失败，检查请求次数与最终证据。"""
    facts = [fact("index","159919","399006")]
    with pg_engine.begin() as c:
        ident,_ = plan.create(c,DAYS[1],DAYS[2],setup_pool(c)+facts,["159919"])
    calls = []

    def request(source,args):
        """长区间少返回末日，补查返回单日；净值原表故意多返回一个请求外日期。"""
        calls.append(source)
        if source=="szse":
            days = DAYS[:2] if args["start_date"]!=args["end_date"] else DAYS[-1:]
            return dict(columns=["基金代码","日期","基金规模(份)"],data=[["159919",d,100] for d in days])
        if source=="sina":
            return dict(columns=[],data=[])
        if source=="cni":
            return dict(columns=["日期","收盘价"],data=[[DAYS[1],2000]])
        if source=="em":
            return dict(columns="日期 开盘 最高 最低 收盘 成交量 成交额".split(),
                        data=[[d,4,4,4,4,100,40000] for d in DAYS[1:]])
        return dict(columns=["净值日期","单位净值"],data=[[DAYS[0],4],[DAYS[2],4]])

    with pg_engine.connect() as c:
        assert runner.execute(c,ident,request,pause=Mock())["remaining"]==0
        assert calls.count("szse")==2 and calls.count("sina")==1 and calls.count("em")==1
        with c.begin():
            _,payload = report.freeze(c,ident)
        result = report.analyse(payload)
        assert [row[:3] for row in result["indices"]]==[("399006",DAYS[1],"2000"),("399006",DAYS[2],None)]
        assert result["differences"]==[]
        assert any(r[:3]==("159919",DAYS[1],"净值") for r in result["gaps"])
        assert any(r["reason"]=="所属日不符" for r in payload["issues"])
        assert [r[-2:] for r in result["daily"] if r[1]=="current"]==[(False,False),(True,True)]
        assert all(r[2]=="待核" for r in result["daily"] if r[1]=="track")


def test_boundaries(pg_engine):
    """可信休市和停牌只排除相应键；未知日历保留待核数，观测首末齐全仍列中间缺日。"""
    with pg_engine.begin() as c:
        facts = setup_pool(c)+[fact("suspension","510300","日线",DAYS[1],DAYS[2]),
                               fact("calendar","SZ","closed",DAYS[1],DAYS[2])]
        prepare_series(c,[100,None,120],[3,None,3])
        ident,_ = plan.create(c,DAYS[0],"2026-01-08",facts,["510300","159919"])
        _,data = report.freeze(c,ident)
        rows = report.analyse(data)
        shares = next(r for r in rows["coverage"] if r[:2]==("510300","份额"))
        assert shares[2:]==(DAYS[0],DAYS[-1],3,2,1,None)
        assert ("510300",DAYS[1],"份额") in [r[:3] for r in rows["gaps"]]
        assert ("510300",DAYS[1],"日线") not in [r[:3] for r in rows["gaps"]]
        assert all(r[-1] is None for r in rows["coverage"])


def test_same_day_offset_and_split(pg_engine):
    """同日两只各偏差正负一元，池仍相等。独立公式须在折算日分别检出两笔差异。"""
    from app import flow_v2, quality
    with pg_engine.begin() as c:
        facts = setup_pool(c)
        prepare_series(c,[100,210,210],[3,3,3])
        flow_v2.register_event(c,"510300",DAYS[1],DAYS[0],"拆分",2,"confirmed")
        for day,shares in zip(DAYS,[100,110,110]):
            quality.observe(c,"510050","sh",{"统计日期":day,"基金份额":shares},day,"2",{day})
            quality.observe(c,"510050","nav",{"净值日期":day,"单位净值":3},day,"3",{day})
            for k in ("份额","净值"):
                quality.resolve(c,"510050",k,day)
        flow_v2.recompute(c,["510300","510050"])
        ident,_ = plan.create(c,DAYS[1],DAYS[2],facts,["510300","510050"])
        c.exec_driver_sql("""UPDATE flow_daily SET flow=flow+CASE WHEN code='510300' THEN 1 ELSE -1 END
            WHERE method='v2' AND trade_date=%s""",(DAYS[1],))
        _,snapshot = report.freeze(c,ident)
        tables = report.analyse(snapshot)
        assert len(tables["differences"])==2
        assert [r[7:9] for r in tables["daily"] if r[1]=="current"]==[(60,60),(0,0)]


def test_backup_history(pg_engine,tmp_path):
    """在随机模式保存三张新增表，回退保留 v1，再升级、恢复并重放同一份冻结报告。"""
    from alembic import command
    from alembic.config import Config
    from tests.conftest import migrate

    tables = ("history_plan","history_request","history_snapshot")
    with pg_engine.begin() as c:
        facts = setup_pool(c)
        c.exec_driver_sql("INSERT INTO flow_daily VALUES ('510300','2026-01-06',7,1,'v1',now())")
        ident,_ = plan.create(c,DAYS[1],DAYS[2],facts)
        key,data = report.freeze(c,ident)
        with c.connection.driver_connection.cursor() as cursor:
            for table in tables:
                with cursor.copy(f'COPY {table} TO STDOUT (FORMAT binary)') as stream:
                    (tmp_path/table).write_bytes(b''.join(stream))

    # 回退只撤销新增结构，确认旧金额仍可查询。从文件恢复后还要校准 identity 序列。
    with pg_engine.connect() as c:
        cfg = Config("alembic.ini")
        cfg.attributes["connection"] = c
        command.downgrade(cfg,"0002_quality")
        assert c.exec_driver_sql("SELECT flow FROM flow_daily WHERE method='v1'").scalar_one()==7
    migrate(pg_engine)
    with pg_engine.begin() as c:
        with c.connection.driver_connection.cursor() as cursor:
            for table in tables:
                with cursor.copy(f'COPY {table} FROM STDIN (FORMAT binary)') as stream:
                    stream.write((tmp_path/table).read_bytes())
        c.exec_driver_sql("""SELECT setval(pg_get_serial_sequence('history_request','id'),max(id))
                             FROM history_request""")
        restored = c.exec_driver_sql("SELECT payload FROM history_snapshot WHERE digest=%s",(key,)).scalar_one()
        assert plan.digest(restored)==key and report.analyse(restored)==report.analyse(data)
        assert c.exec_driver_sql("SELECT count(*) FROM history_request").scalar_one()>0


def test_saved_response_and_cli(pg_engine,tmp_path,monkeypatch):
    """运行真实 CLI，在原件落盘后中断选值；恢复从已验证的原件继续，网络只调用一次。"""
    with pg_engine.begin() as c:
        facts = setup_pool(c)
    path = tmp_path/"facts.json"
    path.write_text(json.dumps(facts))
    result = main(["plan","--start",DAYS[0],"--end",DAYS[0],"--codes","510300",
                   "--fields","份额","--sources","sse","--facts",str(path)])
    ident = result["id"]
    request = Mock(return_value=dict(columns=["SEC_CODE","STAT_DATE","TOT_VOL"],
                                      data=[["510300",DAYS[0],"1.00"]]))
    execute = runner.execute

    def offline(conn,plan_id):
        """保持 CLI 的建单、锁和事务路径，仅替换上游请求及等待。"""
        return execute(conn,plan_id,request,pause=Mock())

    monkeypatch.setattr(runner,"execute",offline)
    with monkeypatch.context() as fault:
        fault.setattr(runner,"finish",Mock(side_effect=RuntimeError("模拟选值前中断")))
        with pytest.raises(RuntimeError,match="模拟"):
            main(["run",ident])
    assert main(["resume",ident])["calls"]==0
    request.assert_called_once()
    root = main(["report","--id",ident,"--output",str(tmp_path)])
    with open(root+"/input.json") as handle:
        snapshot = json.load(handle)
    record = snapshot["requests"][0]
    assert record["attempts"]==1 and len(record["history"])==2
    assert snapshot["values"][0]["value"]=="10000.00"

"""隔离 PostgreSQL 验收历史分析、精确下载、旧契约及请求成本。"""
import csv
import io
import json
import os
import tracemalloc
from pathlib import Path
from time import perf_counter

from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import event

from app.api.main import app
from tests.history_analysis_fixtures import BASE, CODE, END, FIRST, SECOND, THIRD, history_fixture, long_fixture, monthly_fixtures
from tests.test_query_statistics import publish

CLIENT = TestClient(app)
ROOT = "/api/v2/history"


def query(view, snapshot=None, start=FIRST, end=END, **options):
    """构建明确日期及范围的 API 调用，让各测试可复用同一查询入口。"""
    params = dict(view=view, start=start, end=end, **options)
    if snapshot is not None:
        params["snapshotId"] = snapshot
    response = CLIENT.get(ROOT, params=params)
    assert response.status_code == 200, response.text
    return response.json()


def test_filters_and_replay(pg_engine):
    """两个月度批次不能组成跨月结果；宽区间批次固定后可跨请求重放。"""
    for payload in monthly_fixtures():
        publish(pg_engine, payload)
    assert query("period")["status"] == "no_data"
    ident = publish(pg_engine, history_fixture())
    result = query("period", ident)
    assert result["snapshotId"] == ident
    newer = publish(pg_engine, history_fixture(old=True))
    assert query("period", newer)["snapshotId"] == newer
    assert query("period", ident) == result
    assert CLIENT.get(ROOT, params=dict(view="period", start=BASE, end=END,snapshotId=ident)).status_code == 422
    assert CLIENT.get(ROOT, params=dict(view="period", start=FIRST,end=END,snapshotId="unknown")).status_code == 404
    assert CLIENT.get(ROOT, params=dict(view="period", start="2020-01-01",end=END)).status_code == 422
    assert CLIENT.get(ROOT, params=dict(view="ranking",start=FIRST,end=SECOND)).status_code == 422
    assert CLIENT.get(ROOT, params=dict(view="heatmap",start=FIRST,end=END,code=CODE)).status_code == 422
    assert CLIENT.get("/api/v1/meta").status_code == 200
    assert CLIENT.get("/api/v2/summary",params=dict(date=FIRST,snapshotId=ident)).status_code == 200


def test_ranks_and_heatmap(pg_engine):
    """人工置入两只等值净申购并核对方向、稳定排序、零、缺失、退出和休市。"""
    data = history_fixture()
    ident = publish(pg_engine, data)
    outflow = query("ranking",ident,end=FIRST,order="outflow")
    assert [(r["code"],r["netFlow"]) for r in outflow["rows"]] == [(CODE,"-270"),("510001","-30")]
    assert outflow["zeroCount"] == outflow["missingCount"] == 1
    assert outflow["rankingCoverage"]["netEffective"] == 3
    for row in data["values"]:
        if row["day"] == FIRST and row["kind"] == "份额" and row["code"] in (CODE,"510001"):
            row["value"] = "210" if row["code"] == CODE else "110"
    updated = publish(pg_engine, data)
    assert [r["code"] for r in query("ranking",updated,end=FIRST)["rows"]] == [CODE,"510001"]
    cells = {(r["date"],r["code"]):r for r in query("heatmap",ident)["rows"]}
    assert cells[FIRST,"510002"]["netFlow"] == "0"
    assert cells[FIRST,"510003"]["status"] == "missing"
    assert cells[THIRD,CODE]["status"] == "outside_scope"
    assert cells[END,CODE]["status"] == "closed"
    data["plan"]["facts"].append(dict(kind="suspension",code="510001",start=FIRST,end=SECOND,
                                      visible=BASE,value="份额",source="fixture"))
    for axis in ("calendar","calendar_base"):
        data["plan"][axis]["SH"][THIRD] = "unknown"
    latest = publish(pg_engine,data)
    states = {(r["date"],r["code"]):r["status"] for r in query("heatmap",latest)["rows"]}
    assert states[FIRST,"510001"] == "not_applicable"
    assert states[THIRD,"510001"] == "unknown"


def test_instrument_replay_and_index(pg_engine):
    """沿 v0.4.1 逐日值验证指数等值原件、变更、冲突、退出和旧格式降级。"""
    ident = publish(pg_engine,history_fixture())
    result = query("instrument",ident,code=CODE)
    first, second = result["rows"][:2]
    original = CLIENT.get(f"/api/v2/instruments/{CODE}/series",params=dict(
        start=FIRST,end=END,snapshotId=ident)).json()["items"][0]["item"]
    for key, value in original.items():
        if key in first:
            assert first[key] == value
    assert first["indexCode"]=="000300" and first["indexPoints"]=="1234.56"
    assert len(first["indexEvidence"])==2
    assert second["indexCode"]=="399006" and second["indexStatus"]=="unknown" and second["indexPoints"] is None
    old = publish(pg_engine,history_fixture(old=True))
    row = query("instrument",old,code=CODE)["rows"][0]
    assert row["turnover"] is None and row["indexPoints"] is None and row["netFlow"] is None


def test_periods(pg_engine):
    """跨年周、裁切年、期末缺值、未知分母与加权覆盖均用手算断言。"""
    data = history_fixture()
    ident = publish(pg_engine,data)
    week = query("period",ident,grain="week")["rows"][0]
    assert (week["period"],week["periodEnd"],week["clipped"]) == ("2025-12-29","2026-01-04",True)
    assert week["netFlow"]=="-300" and week["composition"]=="changed"
    years = query("period",ident,grain="year",code=CODE)["rows"]
    assert [r["period"] for r in years]==["2025-01-01","2026-01-01"]
    assert (years[0]["stockDate"],years[0]["shares"],years[0]["stockStatus"]) == (SECOND,None,"missing")
    assert years[0]["netFlow"]=="-270" and years[0]["netEffective"]==1 and years[0]["netExpected"]==2
    assert years[1]["shares"] is None and years[1]["stockStatus"]=="not_applicable"
    from app.api.history_analysis import fold_metric
    merged=fold_metric([dict(amount="1",effectiveCount=1,expectedCount=1),
                        dict(amount="-1",effectiveCount=1,expectedCount=3)])
    assert (merged["amount"],merged["coverageRate"])==("0",.5)
    data["plan"]["calendar_base"]["SH"][THIRD]="unknown"
    unknown=publish(pg_engine,data)
    assert query("period",unknown,grain="week")["rows"][0]["netExpected"] is None


def files(result, **extra):
    """下载两格式，验证媒体类型和附件名称，回读数据及元数据表。"""
    params = result["filters"] | dict(snapshotId=result["snapshotId"]) | extra
    raw = {fmt:CLIENT.get(ROOT+"/export",params=params | dict(format=fmt)) for fmt in ("csv","xlsx")}
    assert all(r.status_code==200 for r in raw.values()), [(fmt,r.text[:200]) for fmt,r in raw.items() if r.status_code != 200]
    assert raw["csv"].content.startswith(b"\xef\xbb\xbf")
    assert "text/csv" in raw["csv"].headers["content-type"] and ".csv" in raw["csv"].headers["content-disposition"]
    book=load_workbook(io.BytesIO(raw["xlsx"].content))
    csv_rows=list(csv.DictReader(io.StringIO(raw["csv"].content.decode("utf-8-sig"))))
    sheet=book["历史数据"]
    cells=list(sheet.values)
    return csv_rows, [dict(zip(cells[0],r,strict=True)) for r in cells[1:]], book


def test_export_roundtrip(pg_engine, monkeypatch):
    """逐键逐字段比对四视图的 API/CSV/XLSX，覆盖导出失败、空结果和无有效摘要。"""
    from app.api.history_export import csv_field, cell_value
    ident=publish(pg_engine,history_fixture())
    for view, end, opts in [("ranking",FIRST,dict(order="outflow")),("heatmap",END,{}),
                            ("instrument",END,dict(code=CODE)),("period",END,dict(grain="week"))]:
        result=query(view,ident,end=end,**opts)
        csv_rows,xlsx,book=files(result)
        assert len(csv_rows)==len(xlsx)==len(result["rows"])
        notes=dict(list(book["说明"].values)[1:])
        for source,row_csv,row_xlsx in zip(result["rows"],csv_rows,xlsx,strict=True):
            for k,v in source.items():
                assert row_xlsx[k] == (str(v) if isinstance(v,float) else cell_value(v))
                sanitized=csv_field(k,v)
                assert row_csv[k] == ("" if sanitized is None else str(sanitized))
            assert row_csv["snapshotId"]==notes["snapshotId"]==ident
        assert any(row[0]=="snapshotId" and row[1]==ident for row in book["说明"].values)
        assert not any(cell.data_type=="f" for row in book["历史数据"] for cell in row)
    assert csv_field("note"," =1")=="' =1" and csv_field("netFlow","-270")=="-270"
    assert query("ranking",ident,end=FIRST)["rows"] == []
    params=dict(view="ranking",start=FIRST,end=FIRST,snapshotId=ident,format="csv")
    assert CLIENT.get(ROOT+"/export",params=params).status_code==409
    assert CLIENT.get(ROOT+"/export",params=params | {"snapshotId":""}).status_code==422
    for invalid in (dict(format="xls"),dict(end="2025-12-31"),dict(snapshotId="missing")):
        assert CLIENT.get(ROOT+"/export",params=params|invalid).status_code in (404,422)
    from app.api import history_export
    def fail_output(*args):
        """模拟文件生成异常，以验证接口只返回错误 JSON。"""
        raise OSError("fixture")
    monkeypatch.setattr(history_export,"csv_bytes",fail_output)
    response=CLIENT.get(ROOT+"/export",params=params | dict(order="outflow"))
    assert response.status_code==500 and response.json()["detail"]["code"]=="export_failed"
    assert "content-disposition" not in response.headers


def test_cost_and_browser_fixture(pg_engine):
    """捕获实际 SQL 次数、时间与大窗口指标，并导出供浏览器逐键复核的真实响应。"""
    results = {}
    scenarios = [("4","period",history_fixture()),("23","period",history_fixture(23)),
                 ("1830d","period",long_fixture())]
    if os.getenv("ETF_HISTORY_MEASURE")=="1":
        wide=long_fixture(days=366)
        for fact in wide["plan"]["facts"]:
            fact["visible"] = min(fact["visible"], wide["plan"]["start"])
            fact["start"] = min(fact["start"], wide["plan"]["start"])
        for product in wide["plan"]["pool"]:
            product["listed_date"] = wide["plan"]["start"]
        scenarios.append(("366d","heatmap",wide))
    for label, view, payload in scenarios:
        ident=publish(pg_engine,payload)
        start=payload["plan"]["start"]
        statements=[]
        def record(conn,cursor,sql,args,context,many):
            """记录实际 SQL 条数，确保扩池和区间扩展不会产生逐键读库。"""
            statements.append(sql)
        event.listen(pg_engine,"before_cursor_execute",record)
        tracing=os.getenv("ETF_HISTORY_MEASURE")=="1"
        if tracing:
            tracemalloc.start()
        before=perf_counter()
        try:
            result=query(view,ident,start=start,**({"grain":"year"} if view=="period" else {}))
            elapsed=perf_counter()-before
            assert len(statements)==3
            csv_response=CLIENT.get(ROOT+"/export",params=result["filters"] | dict(snapshotId=ident,format="csv"))
            assert csv_response.status_code==200
            xlsx_response=CLIENT.get(ROOT+"/export",params=result["filters"] | dict(snapshotId=ident,format="xlsx"))
            assert xlsx_response.status_code==200
            peak=tracemalloc.get_traced_memory()[1] if tracing else None
            assert len(statements)==9
            print("history-cost",label,view,"rows",len(result["rows"]),"SQL",len(statements)//3,"json",len(json.dumps(result)),
                  "ms",round(elapsed*1000),"csv",len(csv_response.content),"xlsx",len(xlsx_response.content),"peak",peak)
        finally:
            event.remove(pg_engine,"before_cursor_execute",record)
            if tracing:
                tracemalloc.stop()
        if label=="4":
            results={view:query(view,ident,end=FIRST if view=="ranking" else END,**options)
                     for view,options in (("ranking",dict(order="outflow")),("instrument",dict(code=CODE)),
                                          ("heatmap",{}),("period",dict(grain="week")))}
            results["catalogue"]=CLIENT.get("/api/v2/snapshots").json()
    target=Path("/tmp/etf050-contract")
    target.mkdir(exist_ok=True)
    (target/"data.json").write_text(json.dumps(results),encoding="utf-8")
    for fmt in ("csv","xlsx"):
        heat=results["heatmap"]
        response=CLIENT.get(ROOT+"/export",params=heat["filters"] | dict(
            snapshotId=heat["snapshotId"],format=fmt))
        assert response.status_code==200
        (target/("heatmap."+fmt)).write_bytes(response.content)


def test_history_bounds_and_fallback(pg_engine, monkeypatch, tmp_path):
    """验证展开键硬上限、静态产物缺失和旧入口回退，预览路径不吞 API 错误。"""
    from app.api import main
    large=long_fixture(28)
    ident=publish(pg_engine,large)
    params=dict(view="period",start=large["plan"]["start"],end=END,snapshotId=ident)
    assert CLIENT.get(ROOT,params=params).json()["detail"]["parameter"]=="end"
    assert CLIENT.get(ROOT+"/export",params=params | dict(format="xlsx")).status_code==422
    (tmp_path/"index.html").write_text("旧页面",encoding="utf-8")
    built=tmp_path/"home"
    built.mkdir()
    (built/"index.html").write_text("历史预览",encoding="utf-8")
    monkeypatch.setattr(main,"STATIC_DIR",tmp_path)
    assert CLIENT.get("/preview/history").text=="历史预览"
    (built/"index.html").unlink()
    assert CLIENT.get("/preview/history").status_code==503
    assert CLIENT.get("/legacy").text=="旧页面"
    assert CLIENT.get("/api/v1/meta").status_code==200

"""只读查询入口。单请求复用一致性事务，跨请求以不可变摘要和条件游标重放。"""
import base64
import json
from datetime import date

from fastapi import APIRouter, HTTPException, Request

from ..backfill.plan import dates
from ..flow_v2 import cutoff
from .snapshot import Snapshot, select_snapshot



def fail(parameter, status=422):
    """将解析失败、边界错误和未知资源转为带参数名的稳定响应。"""
    raise HTTPException(status, detail=dict(code="not_found" if status==404 else "invalid_parameter",
                                            parameter=parameter))


def iso(value, name, latest):
    """只接受规范 ISO 自然日，显式日期不得晚于上海已收盘日期。"""
    try:
        parsed = date.fromisoformat(value)
        if parsed.isoformat()!=value or parsed>latest:
            fail(name)
    except (TypeError,ValueError):
        fail(name)
    return value


def encode_cursor(binding, last):
    """把上一页末条代码及固定查询条件编码为续页标记。"""
    return base64.urlsafe_b64encode(json.dumps([*binding,last]).encode()).decode()


def after(cursor, binding):
    """核对批次和查询条件，拒绝跨快照、跨日及格式损坏的游标。"""
    try:
        data=json.loads(base64.b64decode(cursor,altchars=b"-_",validate=True))
        if not isinstance(data,list) or data[:-1]!=binding or not isinstance(data[-1],str):
            fail("cursor")
        return data[-1]
    except (TypeError,ValueError,IndexError):
        fail("cursor")


def respond(conn, params, view, code=None):
    """验证入口参数并选定唯一快照，生成四种同口径响应；所有路径只读取数据库。"""
    common={"scope","method","snapshotId"}
    allowed = {"start","end"} if view=="statistics" else {"date"}
    if view=="instruments":
        allowed.update({"limit","cursor"})
    for key in params:
        if key not in common|allowed or len(params.getlist(key))!=1:
            fail(key)
    scope, ident = params.get("scope","track"),params.get("snapshotId")
    if scope not in ("current","observe","track"):
        fail("scope")
    if params.get("method","v2")!="v2":
        fail("method")
    if ident=="":
        fail("snapshotId")
    latest = cutoff(conn)
    if view=="statistics":
        start,end = [iso(params.get(k),k,latest) for k in ("start","end")]
        if not 0<=(date.fromisoformat(end)-date.fromisoformat(start)).days<366:
            fail("end")
    else:
        start=end=iso(params["date"],"date",latest) if "date" in params else None
    try:
        limit=int(params.get("limit","50"))
        if not 1<=limit<=100:
            fail("limit")
    except ValueError:
        fail("limit")
    cursor=params.get("cursor")
    if cursor is not None and not ident:
        fail("snapshotId")

    record=select_snapshot(conn,ident,start,end)
    result=dict(method="v2",scope=scope,snapshotId=None,generatedAt=None,unit="元",
                scopeLabel="以该批当前池回溯" if scope=="current" else scope)
    result.update(dict(start=start,end=end) if view=="statistics" else dict(date=start))
    if not record:
        if ident:
            fail("snapshotId",404)
        return dict(result,status="no_data",items=[],coverageRate=None,reason="无覆盖请求范围的冻结批次")
    snapshot=Snapshot(record["payload"])
    plan=snapshot.plan
    result.update(snapshotId=record["digest"],generatedAt=record["created_at"],
                  sampleScope="sample" if snapshot.sample else "full")
    if start is None:
        # 默认日期受本批可核日历和收盘时间双重约束。显式休市日则保留原日。
        markets={p["market"] for p in snapshot.products}
        days=sorted({d for m in markets for d in plan["calendar"][m]},reverse=True)
        start=end=next((d for d in days if plan["start"]<=d<=min(plan["end"],str(latest))
                        and any(snapshot.calendar(m,d)=="open" for m in markets)),None)
        result["date"]=start
        if start is None:
            return dict(result,status="no_data",items=[],coverageRate=None)
    if start<plan["start"] or end>plan["end"]:
        fail("start" if view=="statistics" and start<plan["start"] else "end" if view=="statistics" else "date")
    if view=="statistics":
        items=[]
        for day in dates(start,end):
            daily,_,_=snapshot.daily(day,scope)
            if daily["status"]!="closed":
                items.append(daily)
        return dict(result,status="ok",items=items)

    summary,rows,registered=snapshot.daily(start,scope)
    if view=="summary":
        return dict(result,**summary)
    if view=="detail":
        if code not in registered:
            fail("code",404)
        item=next((r for r in rows if r["code"]==code),None)
        return dict(result,item=item,status=summary["status"] if item or summary["status"]=="closed" else "outside_scope")
    binding=[record["digest"],start,scope,"v2"]
    if cursor is not None:
        last=after(cursor,binding)
        if last not in {r["code"] for r in rows}:
            fail("cursor")
        rows=[r for r in rows if r["code"]>last]
    token=encode_cursor(binding,rows[limit-1]["code"]) if len(rows)>limit else None
    return dict(result,status=summary["status"],items=rows[:limit],nextCursor=token)


def register(app, db):
    """将冻结查询与当前状态路由绑定到应用的只读事务工厂，所有响应沿用一致性隔离级别。"""
    router = APIRouter(prefix="/api/v2")

    @router.get("/summary")
    def summary(request: Request):
        """返回指定日两个指标的已知合计和各自覆盖率。"""
        with db() as conn:
            return respond(conn,request.query_params,"summary")

    @router.get("/instruments")
    def instruments(request: Request):
        """按代码升序返回同一摘要下的一页贡献行及下一页游标。"""
        with db() as conn:
            return respond(conn,request.query_params,"instruments")

    @router.get("/instruments/{code}")
    def detail(request: Request, code: str):
        """展示单只基金的两期份额、折算与来源；未知代码返回 404。"""
        with db() as conn:
            return respond(conn,request.query_params,"detail",code)

    @router.get("/statistics")
    def statistics(request: Request):
        """在同批闭区间中逐日计算，对日历未知行保留显式状态。"""
        with db() as conn:
            return respond(conn,request.query_params,"statistics")

    # 新查询复用本模块的参数校验器，待路由注册时导入以避免模块初始化循环。
    from . import detail_queries, data_status, history_analysis, history_export

    @router.get("/snapshots")
    def snapshots(request: Request):
        """分页返回冻结范围和代码；每次只查询小型计划字段，摘要可跨请求重放。"""
        with db() as conn:
            return detail_queries.catalogue(conn, request.query_params)

    @router.get("/instruments/{code}/series")
    def instrument_series(request: Request, code: str):
        """返回单批闭区间单只贡献，拒绝跨批补齐及未知对象。"""
        with db() as conn:
            return detail_queries.series(conn, code, request.query_params)

    @router.get("/data-status")
    def status(request: Request):
        """同次读取当前各字段新鲜度和最近任务窗口，全部操作为只读。"""
        with db() as conn:
            return data_status.current_status(conn, request.query_params)

    @router.get("/history")
    def history(request: Request):
        """返回历史分析的表格列、规范筛选与固定批次数据，只读取隔离快照。"""
        with db() as conn:
            return history_analysis.analysis(conn, request.query_params)

    @router.get("/history/export")
    def export_history(request: Request):
        """先在只读事务中固定分析结果，结束事务后生成完整下载文件。"""
        format_name = request.query_params.get("format")
        if format_name not in ("csv", "xlsx"):
            fail("format")
        with db() as conn:
            result = history_analysis.analysis(conn, request.query_params, exporting=True)
        return history_export.download(result, format_name)

    app.include_router(router)

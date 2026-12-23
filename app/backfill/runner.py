"""历史请求逐片执行。数据库会话锁涵盖网络等待，数据库事务只涵盖登记和提交。"""
import time

from .. import calendar, config, flow_v2, quality, store
from ..ingest.verified import Round, bounds
from decimal import Decimal
from ..source_check.capture import failure, fetch
from ..source_check.normalize import SCHEMA, iso, normalize
from ..source_check.plan import SOURCES
from .plan import digest


def arguments(task):
    """把冻结任务转换成白名单接口参数。按代码拉取的新浪全表在单批只请求一次。"""
    source, days, code = task["source"], task["days"], task["codes"][0]
    if source == "sse":
        return {"date_string":days[0].replace("-","")}
    if source == "sina":
        return {"symbol":("sh" if code.startswith("5") else "sz")+code}
    args = bounds(days)
    if source == "nav":
        args["fund"] = code
    elif source != "szse":
        args["symbol"] = code
        if source == "em":
            args.update(period="daily",adjust="")
    return args


def finish(conn, job, table):
    """在提交断点的同一事务中解释源表，保存原件摘要与实际命中的日期。

    同市场多个代码共享单日补查。拒绝行仍由 v2 保存原值，冲突行不能计作补齐。
    指数使用独立代码键，返回行含代码时须与请求匹配。
    """
    task = job.task
    source, codes, days = task["source"], task["codes"], task["days"]
    extra, points = [], {}
    if source in ("cs","cni"):
        # 同日重复行只接受等值，不同收盘点数保留在原表并从有效集合剔除。
        for values in table["data"]:
            row = dict(zip(table["columns"],values,strict=True))
            day = iso(row.get("日期"))
            result = normalize(source,row,{})
            if day in days and not result.get("reason") and str(row.get("指数代码",codes[0])).zfill(6)==codes[0]:
                points.setdefault(day,set()).add(Decimal(result["value"]["点"]))
        points = {day:str(next(iter(v))) for day,v in points.items() if len(v)==1}
    else:
        # 离线复用逐行校验与选值。回调返回已下载原件，不再产生第二次网络调用。
        session = Round(conn,lambda endpoint,args: table)
        session.batch = f"history-{job.id}-{job.attempts}"
        session.ingest(source,arguments(task),codes,days)
        if session.errors:
            raise ValueError("原表格式无法重放")
        kind = SCHEMA[source][0]
        if source == "szse" and len(days)>1:
            for day in days:
                missing = [c for c in codes if (kind,c,day) not in session.found]
                if missing:
                    extra.append(dict(source=source,codes=missing,days=[day]))
        if source == "sina" and "em" in job.sources:
            missing = [d for d in days if (kind,codes[0],d) not in session.found]
            if missing:
                extra.append(dict(source="em",codes=codes,days=missing))
    for item in extra:
        conn.exec_driver_sql("INSERT INTO history_request(plan,task,task_key) VALUES (%s,%s::jsonb,%s) ON CONFLICT DO NOTHING",
                             (job.plan,quality.encode(item),digest(item)))
    evidence = dict(raw=table,digest=digest(table),points=points)
    conn.exec_driver_sql("UPDATE history_request SET state='done',evidence=%s::jsonb WHERE id=%s",
                         (quality.encode(evidence),job.id))


def execute(conn, ident, request=fetch, pause=time.sleep):
    """在冻结计划的单轮预算内执行或恢复。返回实际调用数、停止原因及剩余分片数。

    每次先提交尝试编号，再下载。进程中断会留下 running；恢复可重取该片。
    完成位置与选值一起提交，已完成任务不会被重取。新一轮可重试上轮限流。
    """
    plan = store.query(conn,"SELECT definition FROM history_plan WHERE id=%s",(ident,)).one()["definition"]
    stopped, tried = set(), []
    rebuilt = False
    for _ in range(plan["budget"]):
        with store.collection_lock(conn) as acquired:
            if not acquired:
                break
            with conn.begin():
                blocked = [key for key,entry in SOURCES.items() if entry[0] in stopped]
                job = conn.exec_driver_sql("""UPDATE history_request SET state='running',
                    history=history || CASE WHEN evidence ? 'raw' THEN '[]'::jsonb
                        ELSE jsonb_build_array(jsonb_build_object('started',clock_timestamp())) END,
                    attempts=attempts+CASE WHEN evidence ? 'raw' THEN 0 ELSE 1 END
                    WHERE id=(SELECT id FROM history_request WHERE plan=%s AND state<>'done'
                    AND NOT(id=ANY(%s)) AND NOT(task->>'source'=ANY(%s)) ORDER BY id LIMIT 1)
                    RETURNING *, (SELECT definition->'sources' FROM history_plan WHERE id=%s) AS sources""",(ident,tried,blocked,ident)).first()
            if not job:
                break
            source = job.task["source"]
            # 原表先单独持久化，选值途中崩溃时校验摘要重放，避免二次占用上游配额。
            if job.evidence and "raw" in job.evidence:
                if digest(job.evidence["raw"]) != job.evidence["digest"]:
                    raise ValueError("分片原件摘要不符")
                with conn.begin():
                    finish(conn,job,job.evidence["raw"])
                continue
            # 恢复和跨进程接力也需尊重来源间隔，首个请求同样等待。
            pause(max(2,config.REQUEST_INTERVAL_SEC))
            tried.append(job.id)
            try:
                table = request(source,arguments(job.task))
            except Exception as exc:
                reason = failure(exc)
                if reason in ("限流","拒绝访问"):
                    stopped.add(SOURCES[source][0])
                with conn.begin():
                    conn.exec_driver_sql("""UPDATE history_request SET state=%s,history=history ||
                        jsonb_build_array(jsonb_build_object('finished',clock_timestamp(),'status',%s::text))
                        WHERE id=%s""",(reason,reason,job.id))
                continue
            with conn.begin():
                evidence = dict(raw=table,digest=digest(table))
                conn.exec_driver_sql("""UPDATE history_request SET evidence=%s::jsonb,
                        history=history || jsonb_build_array(jsonb_build_object('finished',clock_timestamp(),
                        'status','已取得响应')) WHERE id=%s""",
                                     (quality.encode(evidence),job.id))
            with conn.begin():
                finish(conn,job,table)
    remaining = store.query(conn,"SELECT count(*) n FROM history_request WHERE plan=%s AND state<>'done'",
                            (ident,)).one()["n"]
    # 上轮中断可能发生在最后一片提交后，允许零新增请求时重建派生账。
    with store.collection_lock(conn) as acquired:
        if acquired:
            with conn.begin():
                calculate(conn,plan)
                rebuilt = True
    return dict(calls=len(tried),remaining=remaining,stopped=sorted(stopped),recomputed=rebuilt)


def calculate(conn, plan):
    """把有据日历用于隔离库计算，冻结报告前重建本批各代码 v2 派生值。

    重算使用数据库当前完整上界，避免短窗回补清除该代码更晚的 v2 历史。
    """
    for market,axis in plan["calendar"].items():
        rows = [(day,int(flag=="open")) for day,flag in axis.items() if flag!="unknown"]
        calendar.persist_calendar(conn,market,rows,"history/"+digest(plan["facts"]))
    flow_v2.recompute(conn,[p["code"] for p in plan["pool"]])

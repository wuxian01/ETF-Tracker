"""构建历史补采计划。所有日期属于上海市场，区间资料均附来源。"""
import hashlib
from collections import Counter
from datetime import date, timedelta

from .. import flow_v2, quality
from ..ingest.verified import windows

CORE = ("日线", "份额", "净值")
ENDPOINTS = ("sse", "szse", "sina", "em", "nav", "cs", "cni")


def digest(data):
    """对稳定编码的业务内容取摘要，用于区分计划版本并验证离线重放。"""
    return hashlib.sha256(quality.encode(data).encode()).hexdigest()


def records(conn, sql, params=()):
    """将确定顺序的查询结果转换为可冻结的字典，保留 NUMERIC 和日期的文本精度。"""
    return [{k: str(v) if v is not None else None for k, v in row.items()}
            for row in conn.exec_driver_sql(sql, params).mappings()]


def dates(start, end):
    """以 ISO 日期升序遍历含首尾的自然日，保留日历缺口以便逐日标记未知。"""
    current = date.fromisoformat(start)
    while current <= date.fromisoformat(end):
        yield current.isoformat()
        current += timedelta(days=1)


def applicable(facts, kind, code, day):
    """筛选指定业务日的有效资料。区间左闭右开，例如退出日当天已不在池中。"""
    return {r["value"] for r in facts if r["kind"] == kind and r["code"] == code
            and r["start"] <= day and (not r.get("end") or day < r["end"])}


def validate_facts(facts):
    """校验外部区间资料的来源与日期。重叠异值保留供下游标待核，禁止覆盖原记录。"""
    allowed = {"pool", "index", "roster", "listing", "calendar", "suspension"}
    for row in facts:
        if row["kind"] not in allowed or not row["source"].strip() or not row["value"].strip():
            raise ValueError("缺少资料类型、取值或出处")
        date.fromisoformat(row["visible"])
        start = date.fromisoformat(row["start"])
        if row.get("end") and date.fromisoformat(row["end"]) <= start:
            raise ValueError("区间结束须晚于开始")
        enums = {"pool":{"track","observe","out"}, "listing":{"listed","out"},
                 "calendar":{"open","closed"}, "roster":{"complete","partial"},
                 "suspension":set(CORE)}
        if row["kind"] in enums and row["value"] not in enums[row["kind"]]:
            raise ValueError("资料取值非法")


def calendar_axis(conn, market, start, end, facts):
    """从首日前最近可信开市日开始冻结日历，覆盖库内资料与有出处的补录区间。

    数据库与补录冲突时记未知。连续未知自然日会阻断基期，不能跨洞计算。
    """
    old = conn.exec_driver_sql("""SELECT max(trade_date) FROM trading_calendar WHERE
        market=%s AND trade_date<%s AND confidence='verified' AND is_open=1""",(market,start)).scalar()
    origins = [start] + ([str(old)] if old else [])
    for r in facts:
        if r["kind"] == "calendar" and r["code"] == market and r["start"] < start and r["value"] == "open":
            boundary = min(date.fromisoformat(r.get("end") or start), date.fromisoformat(start))
            origins.append(str(boundary - timedelta(days=1)))
    prior = max((d for d in origins if d < start), default=start)
    rows = conn.exec_driver_sql("""SELECT trade_date,is_open FROM trading_calendar WHERE
        confidence='verified' AND market=%s AND trade_date BETWEEN %s AND %s""",(market,prior,end))
    known = {str(d): "open" if flag else "closed" for d,flag in rows}
    axis = {}
    for day in dates(prior,end):
        flags = applicable(facts,"calendar",market,day)
        if day in known:
            flags.add(known[day])
        axis[day] = flags.pop() if len(flags)==1 else "unknown"
    return axis


def shards(plan):
    """按真实入口生成首轮分片。沪市同日和深市同段均合并代码，日线每只只拉一次。"""
    for market, axis in plan["calendar"].items():
        pool = [r["code"] for r in plan["pool"] if r["market"] == market]
        if not pool:
            continue
        days = [d for d in sorted(axis) if axis[d]=="open"]
        target = [d for d in days if d >= plan["start"]]
        if "份额" in plan["fields"]:
            segments = ([d] for d in days) if market=="SH" else windows(days)
            for segment in segments:
                yield dict(source="sse" if market=="SH" else "szse",codes=pool,days=segment)
        if not target:
            continue
        for code in pool:
            if "日线" in plan["fields"]:
                yield dict(source="sina",codes=[code],days=target)
            if "净值" in plan["fields"]:
                for segment in windows(target):
                    yield dict(source="nav",codes=[code],days=segment)
    for code, market in plan["indices"].items():
        days = [d for d in sorted(plan["calendar"][market]) if d>=plan["start"]
                and plan["calendar"][market][d]=="open"
                and any(applicable(plan["facts"],"index",p["code"],d)=={code} for p in plan["pool"])]
        for segment in windows(days):
            yield dict(source="cni" if code.startswith("399") else "cs",codes=[code],days=segment)


def create(conn, start, end, facts, codes=None, fields=CORE, budget=120, sources=ENDPOINTS):
    """在一个一致性事务中冻结范围、原账和来源，返回计划编号、调用上界与体积估算。

    start/end 为闭区间。首次试跑前按每次返回 1 MiB 粗估存储，实际大小由试采修订。
    相同输入复用计划与请求键，已经完成的断点不重置。
    """
    validate_facts(facts)
    date.fromisoformat(start)
    date.fromisoformat(end)
    if not sources or set(sources) - set(ENDPOINTS):
        raise ValueError("来源不在历史接口白名单")
    if not fields or set(fields)-set(CORE) or budget < 1 or not start <= end <= str(flow_v2.cutoff(conn)):
        raise ValueError("日期、字段或预算无效")
    historical = sorted({r["code"] for r in facts if r["kind"]=="pool" and r["value"]!="out"
                         and r["start"]<=end and (not r.get("end") or r["end"]>start)})
    pool = records(conn,"""SELECT code,name,market,listed_date,in_pool FROM instrument WHERE
        in_pool=1 OR code=ANY(%s) ORDER BY code""",(historical,))
    if set(historical)-{r["code"] for r in pool}:
        raise ValueError("历史池存在未初始化的标的")
    full_codes = [r["code"] for r in pool]
    if codes:
        pool = [r for r in pool if r["code"] in codes]
        if len(pool)!=len(set(codes)):
            raise ValueError("代码未初始化或不在池内")
    if not pool:
        raise ValueError("请初始化持仓池")
    markets = sorted({r["market"] for r in pool})
    axis = {m:calendar_axis(conn,m,start,end,facts) for m in markets}
    # 指数日历按指数所属市场取值，同一指数可被两个市场的 ETF 跟踪。
    indices = {r["value"]:("SZ" if r["value"].startswith("399") else "SH") for r in facts for p in pool if r["kind"]=="index"
               and r["code"]==p["code"] and r["start"]<=end and (not r.get("end") or start<r["end"])}
    for market in set(indices.values())-set(axis):
        axis[market] = calendar_axis(conn,market,start,end,facts)
    plan = dict(start=start,end=end,pool=pool,facts=facts,calendar=axis,indices=indices,
                fields=sorted(set(fields)),budget=budget,method="v2",full_codes=full_codes,sources=sorted(set(sources)))
    # 单独冻结数据库日历，查询可排除当时尚未公开的补录资料。
    plan["calendar_base"] = {}
    for market, days in axis.items():
        rows = conn.exec_driver_sql("""SELECT trade_date,is_open FROM trading_calendar
            WHERE market=%s AND confidence='verified' AND trade_date BETWEEN %s AND %s""",
            (market,min(days),end))
        plan["calendar_base"][market] = {str(d): "open" if flag else "closed" for d,flag in rows}
    items = []
    for shard in shards(plan):
        if shard["source"]=="sina" and "sina" not in sources and "em" in sources:
            shard["source"] = "em"
        if shard["source"] in sources:
            items.append(shard)
    # 深市多日区间最多每天一次补查，新浪每只基金最多触发一次备源区间请求。
    upper = Counter(t["source"] for t in items)
    upper["szse"] += sum(len(t["days"]) for t in items if t["source"]=="szse" and len(t["days"])>1)
    if "em" in sources:
        upper["em"] += upper["sina"]
    plan["estimate"] = dict(initial=len(items),upper=dict(upper),bytes=sum(upper.values())*1048576)
    baseline = records(conn,"""SELECT code,trade_date,method,flow,cover FROM flow_daily
        WHERE code=ANY(%s) AND trade_date BETWEEN %s AND %s ORDER BY 1,2,3""",
        ([r["code"] for r in pool],start,end))
    # 保存建单时有效输入的原件摘要、批次和规范值，后续修订仍可回查原口径。
    plan["initial_values"] = records(conn,"""SELECT e.code,e.kind,e.ts,e.value,o.digest,o.batch
        FROM effective_record e JOIN source_observation o ON o.id=e.observation_id
        WHERE e.method='v2' AND e.freq='1d' AND e.code=ANY(%s) AND e.ts::date BETWEEN %s AND %s
        ORDER BY e.code,e.kind,e.ts""",
        ([p["code"] for p in pool],min(min(days) for days in axis.values()),end))
    ident = digest([plan,baseline])
    conn.exec_driver_sql("INSERT INTO history_plan VALUES (%s,%s::jsonb,%s::jsonb) ON CONFLICT DO NOTHING",
                         (ident,quality.encode(plan),quality.encode(baseline)))
    for task in items:
        conn.exec_driver_sql("INSERT INTO history_request(plan,task,task_key) VALUES (%s,%s::jsonb,%s) ON CONFLICT DO NOTHING",
                             (ident,quality.encode(task),digest(task)))
    return ident,plan["estimate"]

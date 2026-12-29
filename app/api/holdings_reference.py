"""仅为机构档案提供冻结的期末基金参考值，不参与原表差额计算。"""
from decimal import Decimal

from app import store
from app.backfill.plan import applicable, digest
from app.quality import UNITS
from app.source_check.plan import SOURCES
from app.source_check.normalize import SCHEMA, iso, normalize, symbol
from .snapshot import Snapshot
from .statistics import fail


def choose(conn, ident, cutoff, start, end):
    """按截止时刻选一批，先排除未来再按完整池、时间和摘要排序。

    显式请求先判断可见性，再判断范围，不能用 422 泄露未来批次。
    无可见报告期时仅检查显式编号，自动模式无需加载历史值。
    """
    if not ident and not end:
        return None
    row = conn.exec_driver_sql("""SELECT s.digest,s.created_at,s.payload
        FROM history_snapshot s JOIN history_plan p ON p.id=s.plan
        WHERE s.created_at<%s AND (s.digest=%s OR (%s::text IS NULL
            AND p.definition->>'method'='v2' AND p.definition->>'start'<=%s
            AND p.definition->>'end'>=%s))
        ORDER BY (jsonb_array_length(p.definition->'pool')=jsonb_array_length(p.definition->'full_codes'))
            DESC NULLS LAST,s.created_at DESC,s.digest LIMIT 1""",
        (cutoff, ident, ident, start, end)).mappings().first()
    if row is None:
        if ident:
            fail("snapshotId", 404)
        return None
    # 以冻结内容再验证实际覆盖，不用计划中的邻日代替某一端。
    plan = row.payload["plan"]
    if plan.get("method") != "v2" or (end and (plan["start"] > start or plan["end"] < end)):
        if ident:
            fail("snapshotId")
        return None
    return row


def observations(conn, codes, days, created):
    """一次取两期原始观测，使用冻结的批号及行摘要定位，不读取今天的有效值。"""
    result = {}
    for row in conn.exec_driver_sql("""SELECT code,ts::date AS day,batch,digest,provider,
            endpoint,unit,factor,value,raw FROM source_observation
        WHERE code=ANY(%s) AND ts=ANY(%s::date[]) AND fetched_at<=%s
        AND kind='份额' AND freq='1d' AND adj='none' AND rejection IS NULL""",
        (codes, days, created)).mappings():
        key = row.code, row.day.isoformat(), row.batch, row.digest
        # 同一定位若对应多份解释，不凭 SQL 返回顺序猜来源。
        if key in result and result[key] != row:
            result[key] = None
        else:
            result[key] = row
    return result


def verify_value(source, value, market):
    """原表须明确全体口径，并能按来源单位重算出快照份数，否则只显示缺口。

    例如 100 万份换算为 1000000 份。仅有交易所场内统计或单位正确但范围
    不清的记录均不能证明基金全体份额，不能通过机构比例反推。
    """
    if source is None:
        return "evidence"
    endpoint, raw = source.endpoint, source.raw
    if (not isinstance(raw, dict) or endpoint != {"SH": "sse", "SZ": "szse"}.get(market) or
            source.provider != SOURCES[endpoint][0] or raw.get("份额口径") != "基金全体"):
        return "scope"
    # 标准值相等也不能忽略单位或日期冲突，例如份和万份不能直接互换。
    if source.unit != UNITS[endpoint] or source.factor != (10000 if source.unit == "万份" else 1):
        return "unit"
    if (digest(raw) != value["digest"] or iso(raw.get(SCHEMA[endpoint][1])) != value["day"]
            or symbol(raw.get("SEC_CODE", raw.get("基金代码", ""))) != value["code"]):
        return "evidence"
    normalized = normalize(endpoint, raw, {}).get("value")
    if not normalized or Decimal(normalized["份"]) != source.value or source.value != Decimal(value["value"]):
        return "quality"
    return "available"


def reference(snapshot, product, code, day, issues, sources):
    """对单个期末检查日历、上市边界、免测和来源，返回状态、份数及公开来源标识。"""
    if not snapshot:
        return "no_batch", None, None
    if not product:
        return "outside", None, None
    market = product["market"]
    flag = snapshot.calendar(market, day)
    if flag != "open":
        return ("closed" if flag == "closed" else "calendar"), None, None
    # 上市和免测均采用冻结快照在期末已知的事实。未知上市边界也不展示。
    facts = snapshot.facts(day)
    listed = applicable(facts, "listing", code, day)
    if ("out" in listed or (product.get("listed_date") and day < product["listed_date"])
            or "份额" in applicable(facts, "suspension", code, day)):
        return "exempt", None, None
    if not listed and not product.get("listed_date"):
        return "listing", None, None
    # 确认应测后再逐项关联来源，禁止缺件时查最新有效表补值。
    if (code, day) in issues:
        return "quality", None, None
    value = snapshot.values.get((code, day, "份额"))
    if not value:
        return "missing", None, None
    source = sources.get((code, day, value["batch"], value["digest"]))
    state = verify_value(source, value, market)
    if state != "available":
        return state, None, None
    return state, Decimal(value["value"]), source.endpoint


def references(conn, selected, cutoff, codes, base, end):
    """返回批次信息、各期旁列及有折算风险的代码，不向机构列写值。

    折算生效区间左开右闭，已排除事件不参与。现有快照不能证明期间事件
    已查全，未命中风险时仍提示信息未核全，禁止解释为没有折算。
    """
    batch = choose(conn, selected["snapshotId"], cutoff, base, end)
    metadata, snapshot, products, sources, issues, risks = None, None, {}, {}, set(), set()
    if batch:
        metadata = dict(id=batch.digest, createdAt=batch.created_at.astimezone(store.SHANGHAI).isoformat())
        if codes:
            snapshot = Snapshot(batch.payload)
            products = {p["code"]: p for p in snapshot.products}
            sources = observations(conn, codes, [base, end], batch.created_at)
            # 冻结质量账没有逐条公开时刻，只使用已可见批次中该日该字段的阻断标记。
            issues = {(r["code"], r["key_text"][:10]) for r in batch.payload["issues"] if r["kind"] == "份额"}
            risks = {r["code"] for r in batch.payload["events"] if base < r["day"] <= end
                     and r["status"] != "dismissed" and r.get("announced")
                     and r["announced"] <= selected["asOf"]}
    # 基金全体份额与机构无关，每只基金每期只关联一次。
    values = {(code, day): reference(snapshot, products.get(code), code, day, issues, sources)
              for code in codes for day in (base, end)}
    return metadata, values, risks

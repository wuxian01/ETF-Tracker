"""历史排行、热力图、单只明细和周期汇总的公共只读查询。"""
from calendar import monthrange
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation, localcontext
from itertools import groupby

from ..backfill.plan import applicable, dates
from ..flow_v2 import cutoff
from .detail_queries import SHANGHAI, instrument_day, parameters
from .snapshot import Snapshot, metric, money, select_snapshot
from .statistics import fail, iso

METRICS = ("netFlow", "turnover")
COVER = ("netEffective", "netExpected", "netCoverage", "turnoverEffective",
         "turnoverExpected", "turnoverCoverage")
DAILY = ("date", "code", "status", "netFlow", "turnover", *COVER, "reasons")
COLUMNS = {
    "ranking": ("rank", *DAILY),
    "heatmap": DAILY,
    "instrument": (*DAILY, "shares", "nav", "previousDate", "previousShares", "ratio",
                   "index", "indexCode", "indexPoints", "indexStatus", "indexEvidence", "evidence"),
    "period": ("period", "periodEnd", "actualStart", "actualEnd", "clipped", "unfinished",
               "code", "netFlow", "turnover", *COVER, "composition",
               "stockDate", "shares", "nav", "stockStatus", "reasons"),
}
COMMON = {"view", "start", "end", "snapshotId", "scope", "method"}
OPTIONS = {"ranking": {"order"}, "heatmap": set(), "instrument": {"code"}, "period": {"code", "grain"}}


def read_filter(conn, params, exporting):
    """校验各视图的参数组合并返回规范筛选，日期按已收盘上海自然日解释。

    日级最多 366 天，周期最多 1830 天，排行只有一天。下载必须携带原摘要。
    本函数只读取事务截止日期，不创建快照或修改观测。
    """
    view = params.get("view")
    if view not in OPTIONS:
        fail("view")
    parameters(params, COMMON | OPTIONS[view] | ({"format"} if exporting else set()))
    latest = cutoff(conn)
    start, end = [iso(params.get(key), key, latest) for key in ("start", "end")]
    span = (date.fromisoformat(end) - date.fromisoformat(start)).days + 1
    cap = 1830 if view == "period" else 1 if view == "ranking" else 366
    if not 1 <= span <= cap:
        fail("end")
    scope = params.get("scope", "track")
    if scope not in ("track", "observe", "current"):
        fail("scope")
    if params.get("method", "v2") != "v2":
        fail("method")
    ident = params.get("snapshotId")
    if ident == "" or (exporting and not ident):
        fail("snapshotId")
    code = params.get("code")
    if code == "" or (view == "instrument" and not code):
        fail("code")
    filters = dict(view=view, start=start, end=end, scope=scope, method="v2")
    if code is not None:
        filters["code"] = code
    if view == "ranking":
        order = params.get("order", "inflow")
        if order not in ("inflow", "outflow"):
            fail("order")
        filters["order"] = order
    if view == "period":
        grain = params.get("grain", "month")
        if grain not in ("week", "month", "year"):
            fail("grain")
        filters["grain"] = grain
    return filters, ident, span


def index_evidence(payload):
    """索引已完成的指数请求，只接收请求范围内有原件摘要的正收盘点数。

    同代码同日的相等 Decimal 合并，后续单独判断异值。未完成分片不能补齐历史点数。
    """
    points = defaultdict(lambda: defaultdict(set))
    for row in payload.get("requests", []):
        task = row["task"]
        if task["source"] not in ("cs", "cni") or row["state"] != "done" or not row.get("digest"):
            continue
        code, = task["codes"]
        requested = set(task["days"])
        for day, value in (row.get("points") or {}).items():
            if day not in requested:
                continue
            try:
                value = Decimal(value)
            except (InvalidOperation, TypeError):
                continue
            if value.is_finite() and value > 0:
                points[code, day][value].add((task["source"], row["digest"]))
    return points


def benchmark(points, item, day, state):
    """读取当日唯一生效指数及原件，冲突或缺失保留断点。

    ETF 贡献已由快照按可见资料计算。此处只解释指数，不回写 ETF 金额。
    """
    codes = item.get("index", [])
    if state != "open":
        return dict(indexStatus=state)
    if len(codes) != 1:
        return dict(indexStatus="unknown")
    code = codes[0]
    matches = points.get((code, day), {})
    evidence = sorted({source for sources in matches.values() for source in sources})
    return dict(indexCode=code, indexPoints=money(next(iter(matches))) if len(matches) == 1 else None,
                indexStatus="ok" if len(matches) == 1 else "unknown" if matches else "missing",
                indexEvidence=[dict(source=source, digest=digest) for source, digest in evidence])


def coverage_fields(metrics):
    """把两个指标的分子、分母及比例铺平，供 JSON、表格与两种下载共用。"""
    fields = {}
    for prefix, key in zip(("net", "turnover"), METRICS):
        value = metrics[key]
        fields.update({prefix + "Effective": value["effectiveCount"], prefix + "Expected": value["expectedCount"],
                       prefix + "Coverage": value["coverageRate"]})
    return fields


def daily_row(snapshot, product, day, scope, item, facts, points):
    """将已有贡献附上业务日、状态和独立覆盖。免测、退出、未知和缺值保持可区分。"""
    state, known = instrument_day(snapshot, product, day, scope, item, facts)
    if not known and state != "closed":
        state = "unknown"
    contribution = item or {}
    if state == "open":
        if not contribution.get("netApplicable"):
            status = "not_applicable"
        else:
            status = "missing" if contribution["netFlow"] is None else "ok"
    else:
        status = state
    fields = coverage_fields({key: metric([item] if item else [], key, known or state == "closed") for key in METRICS})
    row = dict(contribution, code=product["code"], date=day, status=status, **fields)
    if points is not None:
        # 独立展示指数缺口，避免把缺点数当作 ETF 的缺口。
        row.update(benchmark(points, contribution, day, state))
    return row


def period_bounds(day, grain):
    """返回自然周期键及结束日。跨年周以所属周周一标识。"""
    parsed = date.fromisoformat(day)
    if grain == "week":
        first = parsed - timedelta(days=parsed.weekday())
        last = first + timedelta(days=6)
    elif grain == "month":
        first = parsed.replace(day=1)
        last = parsed.replace(day=monthrange(parsed.year, parsed.month)[1])
    else:
        first = date(parsed.year, 1, 1)
        last = date(parsed.year, 12, 31)
    return str(first), str(last)


def members(snapshot, day, facts, scope):
    """求可核实的每日成员集合，通过名单和上市证据判定跨期可比性。

    休市仍有成分范围。样本池或名单/上市冲突无法支持全池可比性结论。
    """
    if snapshot.sample or (scope != "current" and applicable(facts, "roster", "*", day) != {"complete"}):
        return None
    codes = set()
    for product in snapshot.products:
        code = product["code"]
        group = applicable(facts, "pool", code, day)
        if scope != "current" and len(group) > 1:
            return None
        included = str(product["in_pool"]) == "1" if scope == "current" else scope in group
        if not included:
            continue
        listed = applicable(facts, "listing", code, day)
        if len(listed) > 1 or (not listed and not product.get("listed_date")):
            return None
        if listed != {"out"} and (not product.get("listed_date") or product["listed_date"] <= day):
            codes.add(code)
    return frozenset(codes)


def fold_metric(values):
    """累加每日金额与覆盖键。1/1 加 1/3 合为 2/4，任一分母未知时期间比例为空。"""
    amounts = [Decimal(value["amount"]) for value in values if value["amount"] is not None]
    with localcontext() as ctx:
        ctx.prec = 120
        total = money(sum(amounts)) if amounts else None
    effective = sum(value["effectiveCount"] for value in values)
    denominators = [value["expectedCount"] for value in values]
    expected = None if None in denominators else sum(denominators)
    return dict(amount=total, effectiveCount=effective, expectedCount=expected,
                coverageRate=effective / expected if expected else None)


def period_rows(days, grain, code):
    """按自然边界聚合实际日期，并取最后可确认应测开市日的存量。

    最后一开市日无份额或净值时各自留空；其后有无法排除的待核日时两项均待核。
    跨期比较上一周期末与本周期首，另检查本周期内各日成员是否发生变化。
    """
    rows, previous = [], None
    for (start, end), group in groupby(days, lambda d: period_bounds(d["date"], grain)):
        span = list(group)
        first, last = span[0]["date"], span[-1]["date"]
        sets = [day["members"] for day in span]
        definite = {roster for roster in sets if roster is not None}
        changed = len(definite) > 1 or previous is not None and sets[0] is not None and previous != sets[0]
        composition = "changed" if changed else "unknown" if None in sets or (rows and previous is None) else (
            "comparable" if rows else "within_period")
        previous = sets[-1]
        measures = {key: fold_metric([day[key] for day in span]) for key in METRICS}
        stock = {}
        if code:
            terminal = next((day for day in reversed(span) if day["state"] not in ("closed", "outside_scope")), None)
            candidate = next((day for day in reversed(span) if day["state"] == "open"), None)
            if terminal:
                # 若期末之后存在待核日，保留最后确认开市日供复核，但不发布旧存量。
                value = candidate["item"] if terminal is candidate else None
                shares = value.get("shares") if value else None
                nav = value.get("nav") if value else None
                stock = dict(stockDate=candidate["date"] if candidate else None, shares=shares, nav=nav,
                             stockStatus="unknown" if terminal is not candidate else
                             "missing" if None in (shares, nav) else "ok")
            else:
                stock = dict(stockStatus="not_applicable")
        reasons = sorted({reason for day in span for reason in day["gaps"]})
        if composition in ("changed", "unknown"):
            reasons.append("期间成分变动" if changed else "期间成分可比性待核")
        rows.append(dict(period=start, periodEnd=end, actualStart=first, actualEnd=last, code=code,
                         clipped=first != start or last != end, unfinished=last != end,
                         composition=composition, reasons=reasons,
                         **{key: value["amount"] for key, value in measures.items()},
                         **coverage_fields(measures), **stock))
    return rows


def analysis(conn, params, exporting=False):
    """选择一个批次，为 JSON 和下载生成同一套有界行及元数据。

    先核对快照范围和展开键上限，再回放逐日贡献。范围包含起止自然日，
    读取始终按批量快照执行；本函数不发出按日或基金的 SQL 查询。
    """
    filters, ident, span = read_filter(conn, params, exporting)
    view, start, end, scope = [filters[key] for key in ("view", "start", "end", "scope")]
    code = filters.get("code")
    record = select_snapshot(conn, ident, start, end)
    result = dict(filters=filters, view=view, columns=COLUMNS[view], rows=[], snapshotId=None,
                  unit="元", shareUnit="份", navUnit="元/份", indexUnit="点")
    if not record:
        if ident:
            fail("snapshotId", 404)
        return dict(result, status="no_data", reason="没有单批覆盖所选范围")
    payload = record["payload"]
    plan = payload["plan"]
    if start < plan["start"] or end > plan["end"]:
        fail("start" if start < plan["start"] else "end")
    # 无论视图是否只显示一只，底层日级贡献复用全池，按实际展开数量限制成本。
    if span * len(plan["pool"]) > 50000:
        fail("end")
    snapshot = Snapshot(payload)
    products = {product["code"]: product for product in snapshot.products}
    if code and code not in products:
        fail("code", 404)
    points = index_evidence(payload) if view == "instrument" else None
    meta = dict(snapshotId=record["digest"], generatedAt=record["created_at"].astimezone(SHANGHAI).isoformat(),
                sampleScope="sample" if snapshot.sample else "full")
    visible, rows, periods = set(), [], []
    # 每个业务日只回放一次全池贡献。周期累加日级覆盖，表格和导出复用相同状态。
    for day in dates(start, end):
        summary, contributions, registered = snapshot.daily(day, scope)
        visible.update(registered)
        by_code = {row["code"]: row for row in contributions}
        facts = snapshot.facts(day)
        if view == "period":
            daily = dict(summary, members=members(snapshot, day, facts, scope))
            if code:
                item = by_code.get(code)
                state, known = instrument_day(snapshot, products[code], day, scope, item, facts)
                if not known and state != "closed":
                    state = "unknown"
                daily.update(state=state, item=item, gaps=item["reasons"] if item else
                             (["日历或适用性待核"] if state == "unknown" else []))
                daily.update({key: metric([item] if item else [], key, known or state == "closed") for key in METRICS})
            periods.append(daily)
        elif view == "instrument":
            if code in registered:
                rows.append(daily_row(snapshot, products[code], day, scope, by_code.get(code), facts, points))
        elif view == "ranking":
            rows, rank_meta = rankings(snapshot, day, scope, contributions, facts, summary, filters["order"])
            meta.update(rank_meta)
        else:
            rows.extend(daily_row(snapshot, product, day, scope, by_code.get(key), facts, None)
                        for key, product in products.items() if key in registered)
    if code and code not in visible:
        fail("code", 404)
    if view == "period":
        rows = period_rows(periods, filters["grain"], code)
    # 明示所有表格列，保证空值在 API、CSV 和 Excel 都按同一列定义落盘。
    rows = [{column: row.get(column) for column in COLUMNS[view]} for row in rows]
    return dict(result, **(meta | dict(status="ok", rows=rows)))


def rankings(snapshot, day, scope, contributions, facts, summary, order):
    """生成单方向排行。按 Decimal 比较，同金额依代码排序，零与缺失另计。"""
    sign = 1 if order == "inflow" else -1
    selected = [row for row in contributions if row["netFlow"] is not None
                and Decimal(row["netFlow"]).compare(Decimal(0)) == sign]
    selected.sort(key=lambda row: row["code"])
    selected.sort(key=lambda row: Decimal(row["netFlow"]), reverse=sign > 0)
    products = {product["code"]: product for product in snapshot.products}
    rows = [dict(daily_row(snapshot, products[row["code"]], day, scope, row, facts, None), rank=i)
            for i, row in enumerate(selected, 1)]
    return rows, dict(dayStatus=summary["status"], rankingCoverage=coverage_fields(summary),
                      zeroCount=sum(row["netFlow"] is not None and Decimal(row["netFlow"]).is_zero()
                                    for row in contributions),
                      missingCount=sum(row["netFlow"] is None and row["netApplicable"] for row in contributions),
                      gaps=summary["gaps"])

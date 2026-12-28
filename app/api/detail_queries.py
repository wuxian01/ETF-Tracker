"""单只冻结序列与批次目录。所有金额重放现有 Snapshot，不查询当前行情补齐历史。"""
import base64
import json
from datetime import date, datetime
from zoneinfo import ZoneInfo

from ..backfill.plan import applicable, dates
from ..flow_v2 import cutoff
from .snapshot import Snapshot, metric, select_snapshot
from .statistics import fail, iso

SHANGHAI = ZoneInfo("Asia/Shanghai")


def parameters(params, allowed):
    """拒绝重复和未知参数，避免 URL 恢复与服务端解释不一致。"""
    for key in params:
        if key not in allowed or len(params.getlist(key)) != 1:
            fail(key)


def page_limit(params, default):
    """读取有限页长。默认值由具体接口决定，所有目录和日志上限均为 100。"""
    try:
        size = int(params.get("limit", str(default)))
    except ValueError:
        fail("limit")
    if not 1 <= size <= 100:
        fail("limit")
    return size


def catalogue(conn, params):
    """分页读取轻量计划字段，按创建时间降序、摘要升序固定续页边界。

    游标只定位排序位置，后续并发追加的新头部不挤入已读页面。禁止读取全部
    payload，以免目录请求复制历史观测。返回代码用于事后批次管理，非历史可见名单。
    """
    parameters(params, {"limit", "cursor"})
    size = page_limit(params, 20)
    before = ident = None
    if "cursor" in params:
        try:
            raw = json.loads(base64.b64decode(params["cursor"], altchars=b"-_", validate=True))
            if not isinstance(raw, list) or len(raw) != 2:
                fail("cursor")
            before = datetime.fromisoformat(raw[0])
            ident = raw[1]
            if before.tzinfo is None or not isinstance(ident, str) or not ident:
                fail("cursor")
        except (TypeError, ValueError, IndexError):
            fail("cursor")
    rows = conn.exec_driver_sql("""
        SELECT s.digest,s.created_at,p.definition->>'start' AS start,
          p.definition->>'end' AS end,p.definition->>'method' AS method,
          p.definition->'pool' AS pool,p.definition->'full_codes' AS full_codes
        FROM history_snapshot s JOIN history_plan p ON p.id=s.plan
        WHERE p.definition->>'method'='v2' AND
          (%s::timestamptz IS NULL OR s.created_at<%s OR (s.created_at=%s AND s.digest>%s))
        ORDER BY s.created_at DESC,s.digest ASC LIMIT %s
        """, (before, before, before, ident, size + 1)).mappings().all()
    items = [dict(snapshotId=r["digest"], generatedAt=r["created_at"].astimezone(SHANGHAI),
                  start=r["start"], end=r["end"], method=r["method"],
                  sampleScope="sample" if len(r["pool"]) != len(r["full_codes"]) else "full",
                  codes=sorted(p["code"] for p in r["pool"])) for r in rows[:size]]
    cursor = None
    if len(rows) > size:
        last = rows[size - 1]
        cursor = base64.urlsafe_b64encode(json.dumps(
            [last["created_at"].isoformat(), last["digest"]]).encode()).decode()
    return dict(items=items, nextCursor=cursor)


def instrument_day(snapshot, product, day, scope, item, facts):
    """判断单只标的在指定上海业务日的状态及应测分母是否可核实。

    item 是同批次日级贡献，可为空。facts 已按业务日筛选可见资料。
    已退出或尚未上市的代码没有应测键，即使当日交易日历未知。
    """
    market_state = snapshot.calendar(product["market"], day)
    code = product["code"]
    groups = applicable(facts, "pool", code, day)
    listed = applicable(facts, "listing", code, day)
    membership_known = scope == "current" or len(groups) == 1 or (
        not groups and applicable(facts, "roster", "*", day) == {"complete"})
    listing_known = len(listed) == 1 or (not listed and bool(product.get("listed_date")))
    excluded = listed == {"out"} or bool(product.get("listed_date") and day < product["listed_date"])
    if membership_known:
        excluded = excluded or (str(product["in_pool"]) != "1" if scope == "current" else scope not in groups)
    # 已明确退出或尚未上市的日期没有应测键，不能因日历缺口制造未知分母。
    day_known = membership_known and listing_known and (excluded or market_state != "unknown")
    status = market_state
    if item is None and market_state != "closed":
        status = "outside_scope" if day_known and excluded else "unknown"
    return status, day_known


def series(conn, code, params):
    """在单个不可变批次内返回逐日单只解释和区间已知合计。

    start/end 是上海业务日闭区间，最多 366 自然日。逐日 item 直接复用单日
    查询贡献，保持零、缺失和折算完全一致；范围外与休市不贡献应测天数。
    """
    parameters(params, {"start", "end", "scope", "method", "snapshotId"})
    latest = cutoff(conn)
    start, end = [iso(params.get(k), k, latest) for k in ("start", "end")]
    if not 0 <= (date.fromisoformat(end) - date.fromisoformat(start)).days < 366:
        fail("end")
    scope, ident = params.get("scope", "track"), params.get("snapshotId")
    if scope not in ("track", "observe", "current"):
        fail("scope")
    if params.get("method", "v2") != "v2":
        fail("method")
    if ident == "":
        fail("snapshotId")
    record = select_snapshot(conn, ident, start, end)
    result = dict(code=code, start=start, end=end, scope=scope, method="v2",
                  unit="元", shareUnit="份", navUnit="元/份", snapshotId=None, items=[])
    if not record:
        if ident:
            fail("snapshotId", 404)
        return dict(result, status="no_data", totals=None)
    snapshot = Snapshot(record["payload"])
    plan = snapshot.plan
    if start < plan["start"] or end > plan["end"]:
        fail("start" if start < plan["start"] else "end")
    product = next((p for p in snapshot.products if p["code"] == code), None)
    if product is None:
        fail("code", 404)
    visible = False
    known = True
    contributions, items = [], []
    for day in dates(start, end):
        _, rows, registered = snapshot.daily(day, scope)
        visible = visible or code in registered
        item = next((r for r in rows if r["code"] == code), None)
        status, day_known = instrument_day(snapshot, product, day, scope, item, snapshot.facts(day))
        if status != "closed":
            known = known and day_known
            if item is not None:
                contributions.append(item)
        items.append(dict(date=day, status=status, item=item, denominatorKnown=day_known))
    if not visible:
        fail("code", 404)
    return dict(result, snapshotId=record["digest"],
                generatedAt=record["created_at"].astimezone(SHANGHAI),
                sampleScope="sample" if snapshot.sample else "full", status="ok", items=items,
                totals={k: metric(contributions, k, known) for k in ("netFlow", "turnover")})

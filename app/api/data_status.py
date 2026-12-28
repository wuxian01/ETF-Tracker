"""当前运行库的分字段新鲜度。检查时点及任务窗口来自同一只读事务。"""
from collections import Counter
from datetime import timedelta

from ..backfill.plan import dates
from .detail_queries import SHANGHAI, page_limit, parameters


def freshness(calendar, latest, end):
    """用连续可信自然日推导市场应有日和滞后开市日数。

    latest 是所属字段最近有效业务日。休市可以跨过，缺日历即停止确认；
    从不因另一个字段已更新或某条任务成功而把本键标为最新。
    """
    probe = end
    while calendar.get(str(probe)) == 0:
        probe -= timedelta(days=1)
    expected = str(probe) if calendar.get(str(probe)) == 1 else None
    lag = None
    if latest and expected and latest <= expected:
        axis = list(dates(latest, str(end)))
        if all(d in calendar for d in axis) and calendar.get(latest) == 1:
            lag = sum(calendar[d] == 1 and d > latest for d in axis)
    status = "unknown" if lag is None else "fresh" if lag == 0 else "lagging" if lag < 3 else "stale"
    return dict(latestDate=latest, expectedDate=expected, lagDays=lag, status=status)


def current_status(conn, params):
    """批量聚合当前池四种字段和最近任务，固定五条 SELECT，数量不随基金数增加。

    金额可用性独立查日线 payload 的成交额。日志计数只针对返回窗口，
    时间统一附上海偏移。函数无写入、调度或网络副作用。
    """
    parameters(params, {"limit"})
    limit = page_limit(params, 30)
    checked = conn.exec_driver_sql("SELECT transaction_timestamp()").scalar_one().astimezone(SHANGHAI)
    end = (checked - timedelta(hours=15)).date()
    products = conn.exec_driver_sql(
        "SELECT code,market FROM instrument WHERE in_pool=1 ORDER BY code").mappings().all()
    selected = conn.exec_driver_sql("""
        SELECT e.code,e.kind,max(e.ts::date)::text AS latest,
          max(e.ts::date) FILTER (WHERE e.payload->>'元' IS NOT NULL)::text AS amount_latest
        FROM effective_record e JOIN instrument i ON i.code=e.code
        WHERE i.in_pool=1 AND e.method='v2' AND e.freq='1d' AND e.adj='none'
          AND e.ts::date<=%s AND e.kind IN ('份额','净值','日线')
        GROUP BY e.code,e.kind
        """, (end,)).mappings().all()
    calendars = {"SH": {}, "SZ": {}}
    for market, day, flag in conn.exec_driver_sql("""
        SELECT market,trade_date,is_open FROM trading_calendar
        WHERE confidence='verified' AND trade_date<=%s ORDER BY trade_date
        """, (end,)):
        calendars.setdefault(market, {})[str(day)] = flag
    values = {(r["code"], r["kind"]): r for r in selected}
    items = []
    for product in products:
        calendar = calendars.get(product["market"], {})
        for field in ("日线", "份额", "净值", "成交额"):
            source = values.get((product["code"], "日线" if field == "成交额" else field))
            last = source["amount_latest" if field == "成交额" else "latest"] if source else None
            items.append(dict(code=product["code"], market=product["market"], field=field,
                              **freshness(calendar, last, end)))
    runs = []
    for r in conn.exec_driver_sql("""
        SELECT id,job,target_date,source,status,rows,note,started_at,finished_at
        FROM ingest_run ORDER BY id DESC LIMIT %s
        """, (limit,)).mappings():
        runs.append(dict(r, target_date=str(r["target_date"]),
                         started_at=r["started_at"].astimezone(SHANGHAI).isoformat(),
                         finished_at=r["finished_at"].astimezone(SHANGHAI).isoformat()
                         if r["finished_at"] else None))
    return dict(checkedAt=checked.isoformat(), cutoffDate=str(end),
                markets={m: freshness(c, None, end)["expectedDate"] for m, c in calendars.items()},
                items=items, counts=dict(Counter(r["status"] for r in items)),
                runs=runs, runCounts=dict(Counter(r["status"] for r in runs)), limit=limit)

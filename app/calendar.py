"""交易日历：优先使用 akshare 的沪深交易日历，不可用时退化为工作日近似并明确标注。"""
from __future__ import annotations

from datetime import date, datetime, timedelta

from sqlalchemy import Connection

from .store import query

from . import config, store, writers


def _weekday_dates(start: date, end: date) -> list[tuple[str, int]]:
    """构造含首尾日期的日历，用周一至周五近似开市日。"""
    out = []
    d = start
    while d <= end:
        out.append((d.isoformat(), 0 if d.weekday() >= 5 else 1))
        d += timedelta(days=1)
    return out


def refresh_calendar(conn: Connection) -> dict:
    """刷新两市日历并返回来源、覆盖天数及近似状态。

    v2 只在来源首尾之间推导休市。异常时写入近似标记供提示，
    不得冲掉已验证的休市日，例如国庆假期中的周一不能被改成开市。
    """
    today = date.today()
    start, end = today - timedelta(days=400), today + timedelta(days=60)
    try:
        import akshare as ak  # noqa: F401
        # 接口已于 akshare 1.20.45 更名；兼容新旧名称
        fn = getattr(ak, "calendar_trade_date_hist_sina", None) or getattr(ak, "tool_trade_date_hist_sina")
        df = fn()
        trade_dates = {str(x)[:10] for x in df["trade_date"].astype(str)}
        # 来源可能只公布至年底，不能把下一年尚未发布的日期视为休市。
        if config.FLOW_METHOD_VERSION == "v2":
            start = max(start, date.fromisoformat(min(trade_dates)))
            end = min(end, date.fromisoformat(max(trade_dates)))
        rows = []
        d = start
        while d <= end:
            rows.append((d.isoformat(), 1 if d.isoformat() in trade_dates else 0))
            d += timedelta(days=1)
        source = "akshare.calendar_trade_date_hist_sina"
        approximate = False
    except Exception as e:  # 网络不可用或接口变更
        rows = _weekday_dates(start, end)
        source = f"weekday_fallback({type(e).__name__})"
        approximate = True
    with store.transaction(conn):
        for market in ("SH", "SZ"):
            if config.FLOW_METHOD_VERSION == "v2":
                persist_calendar(conn, market, rows, source, approximate)
            else:
                writers.upsert_calendar(conn, market, rows)
        # 休市更正可能改变多个日期的相邻关系，重建受影响版本后再提交日历。
        if config.FLOW_METHOD_VERSION == "v2" and not approximate:
            from .flow_v2 import recompute
            codes = conn.exec_driver_sql("SELECT DISTINCT code FROM source_observation").scalars().all()
            recompute(conn, codes)
    return {"source": source, "days": len(rows), "approximate": approximate}


def is_trading_day(conn: Connection, d: date | None = None) -> bool:
    """查上交所日历判断指定日期是否开市，缺记录时按工作日估算。"""
    d = d or date.today()
    row = query(conn, "SELECT is_open FROM trading_calendar WHERE market='SH' AND trade_date=%s", (d.isoformat(),)).fetchone()
    if row is None:
        # 日历未覆盖该日期：按工作日近似
        return d.weekday() < 5
    return bool(row["is_open"])


def recent_trading_days(conn: Connection, n: int, end: date | None = None) -> list[str]:
    """最近 n 个交易日（含 end 当天若为交易日），升序。"""
    end = end or date.today()
    rows = query(conn, "SELECT trade_date::text AS trade_date FROM trading_calendar WHERE market='SH' AND is_open=1 AND trade_date<=%s ORDER BY trade_date DESC LIMIT %s",
        (end.isoformat(), n)).fetchall()
    dates = [r["trade_date"] for r in rows][::-1]
    if len(dates) < n:
        # 日历不足时用工作日补齐
        d = end
        while len(dates) < n:
            if d.weekday() < 5 and d.isoformat() not in dates:
                dates.insert(0, d.isoformat())
            d -= timedelta(days=1)
    return dates


def prev_trading_day(conn: Connection, d: str) -> str | None:
    """查找严格早于指定日期的最近沪市开市日，无记录时返回空值。"""
    row = query(conn, "SELECT trade_date::text AS trade_date FROM trading_calendar WHERE market='SH' AND is_open=1 AND trade_date<%s ORDER BY trade_date DESC LIMIT 1",
        (d,)).fetchone()
    return row["trade_date"] if row else None


def last_completed_trading_day(conn: Connection) -> str:
    """最近一个已收盘的交易日：交易日 15:00 前算前一交易日。"""
    now = datetime.now()
    today = now.date()
    if is_trading_day(conn, today) and now.hour >= 15 and (now.hour > 15 or now.minute >= 0):
        return today.isoformat()
    return prev_trading_day(conn, today.isoformat()) or recent_trading_days(conn, 1)[0]


def in_trading_session(now: datetime | None = None) -> bool:
    """是否在连续竞价时段（09:30-11:30, 13:00-15:00），不考虑节假日。"""
    now = now or datetime.now()
    if now.weekday() >= 5:
        return False
    hm = now.hour * 60 + now.minute
    return (9 * 60 + 30 <= hm <= 11 * 60 + 30) or (13 * 60 <= hm <= 15 * 60)


def persist_calendar(conn, market, rows, source, approximate=False):
    """在调用者事务中按市场记录日历可信度，忽略试图降级可信日的近似输入。

    rows 含开市和休市两种自然日。旧库未知记录只有在直接核验后才可参与差分。
    """
    if rows:
        conn.exec_driver_sql("""INSERT INTO trading_calendar
            (market,trade_date,is_open,source,confidence) VALUES (%s,%s,%s,%s,%s)
            ON CONFLICT(market,trade_date) DO UPDATE SET is_open=excluded.is_open,
                source=excluded.source, confidence=excluded.confidence
            WHERE excluded.confidence='verified' OR trading_calendar.confidence<>'verified'""",
            [(market, d, flag, source, "approximate" if approximate else "verified") for d, flag in rows])


def verified_days(conn, market, count, end):
    """取得截止日及以前最近 count 个开市日，按升序返回 ISO 日期。

    包括休市在内的自然日必须连续有据。中间一天未知时拒绝缩短窗口，
    防止最近五日被算成五个随意可用的数据点。end 为上海日期。
    """
    if count < 1:
        raise ValueError("回看天数必须为正")
    rows = query(conn, """SELECT trade_date,is_open,confidence FROM trading_calendar
        WHERE market=%s AND trade_date<=%s ORDER BY trade_date DESC""", (market, end))
    result = []
    for row in rows:
        # 每一步只接受恰好前一个自然日。长假可跨越，日历空洞不能跨越。
        if row["trade_date"] != end or row["confidence"] != "verified":
            break
        if row["is_open"]:
            result.append(end.isoformat())
            if len(result) == count:
                return result[::-1]
        end -= timedelta(days=1)
    raise ValueError(f"{market} 缺少可信交易日历 {end}")

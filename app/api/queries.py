"""查询层：把 PostgreSQL 数据组装为 API 返回结构。与原型 DAO 的字段对齐，前端可直接替换。"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import Connection

from .. import config
from ..calendar import last_completed_trading_day
from ..store import query
from ..flows import flow_summaries


def _number(value: Decimal | None) -> float | None:
    """保留原 API 的 JSON 数值类型，仅在响应边界转换 NUMERIC。"""
    return float(value) if value is not None else None


def _yuan_to_yi(v: Decimal | None) -> float | None:
    """将元换算为亿元并保留两位小数，缺失金额仍为空。"""
    return float(round(v / 100_000_000, 2)) if v is not None else None


def _fen_to_yishou(v: Decimal | None) -> float | None:
    """入库单位是手；页面按万手展示。"""
    return float(round(v / 10_000, 2)) if v is not None else None


def _fen_to_yi(v: Decimal | None) -> float | None:
    """份额入库单位是份；页面按亿份展示。"""
    return float(round(v / 100_000_000, 4)) if v is not None else None


def _meta(conn: Connection) -> dict:
    """以最新日线衡量数据时效，最多检查 60 个开市日，并统计已结束任务。"""
    row = query(conn, "SELECT MAX(ts)::date::text d FROM bar WHERE freq='1d'").fetchone()
    last = row["d"] if row else None
    runs = query(conn, "SELECT status, COUNT(*) n FROM ingest_run WHERE finished_at IS NOT NULL GROUP BY status").fetchall()
    # 数据新鲜度：最新数据日 vs 应有交易日，按交易日历计滞后天数
    expected = last_completed_trading_day(conn)
    stale_days = None
    stale_level = "unknown"
    if last:
        cur = last
        stale_days = 0
        for _ in range(60):
            nxt = query(conn, "SELECT MIN(trade_date)::text d FROM trading_calendar WHERE market='SH' AND is_open=1 AND trade_date>%s",
                (cur,)).fetchone()["d"]
            if not nxt or nxt > expected:
                break
            stale_days += 1
            cur = nxt
        stale_level = "fresh" if stale_days == 0 else ("stale" if stale_days >= 3 else "lagging")
    return {
        "asOf": last,
        "expectedDate": expected,
        "staleDays": stale_days,
        "staleLevel": stale_level,
        "fetchedAt": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "source": "真实数据：新浪（日线）/ 深交所・上交所（份额）/ 东财（净值）",
        "isMock": False,
        "runs": {r["status"]: r["n"] for r in runs},
    }


def list_pool(conn: Connection) -> list[dict]:
    """返回在池基金及披露主体，按配置的指数顺序和代码排列。"""
    rows = query(conn, "SELECT code, name, index_name, holders FROM instrument WHERE in_pool=1 ORDER BY code").fetchall()
    import json
    out = []
    for r in rows:
        out.append({"code": r["code"], "name": r["name"], "index": r["index_name"], "holders": json.loads(r["holders"] or "[]")})
    # 按指数顺序排序，同指数内按代码
    order = {k: i for i, k in enumerate(config.INDEX_ORDER)}
    # 未配置的指数放在最后，同一指数内按代码稳定排列。
    out.sort(key=lambda x: (order.get(x["index"], 99), x["code"]))
    return out


def _pct(a: Decimal | None, b: Decimal | None) -> float | None:
    """计算相对基准 b 的涨跌百分比，缺值或基准为零时返回空值。"""
    return float(round((a / b - 1) * 100, 2)) if a is not None and b else None


def quote(conn: Connection, code: str) -> dict:
    """最新报价：优先盘中快照，否则用最后一根日线。"""
    q = query(conn, "SELECT * FROM quote_latest WHERE code=%s", (code,)).fetchone()
    d1 = query(conn, "SELECT ts::date::text AS ts, close, volume, amount FROM bar WHERE freq='1d' AND code=%s ORDER BY ts DESC LIMIT 2", (code,)).fetchall()
    if q and q["price"] is not None:
        return {"code": code, "price": _number(q["price"]), "prevClose": _number(q["prev_close"]), "pct": _number(q["pct"]), "iopv": _number(q["iopv"]),
                "premium": _number(q["premium"]), "volume": _fen_to_yishou(q["volume"]), "amount": _yuan_to_yi(q["amount"]),
                "quoteTime": q["quote_time"] or q["fetched_at"].strftime("%Y-%m-%d %H:%M:%S"), "source": q["source"], "status": q["status"]}
    if len(d1) >= 1:
        cur = d1[0]
        prev = d1[1]["close"] if len(d1) >= 2 else None
        return {"code": code, "price": _number(cur["close"]), "prevClose": _number(prev), "pct": _pct(cur["close"], prev), "iopv": None, "premium": None,
                "volume": _fen_to_yishou(cur["volume"]), "amount": _yuan_to_yi(cur["amount"]), "quoteTime": cur["ts"] + " 15:00:00",
                "source": "daily_bar", "status": "ok"}
    return {"code": code, "price": None, "prevClose": None, "pct": None, "iopv": None, "premium": None, "volume": None,
            "amount": None, "quoteTime": None, "source": None, "status": "missing"}


def pool_daily(conn: Connection, n: int = 60) -> dict:
    """按日累计全池成交量和成交额，另按跟踪指数拆分成交额。"""
    dates = [r["d"] for r in query(conn, "SELECT DISTINCT ts::date::text d FROM bar WHERE freq='1d' ORDER BY d DESC LIMIT %s", (n,)).fetchall()][::-1]
    if not dates:
        return {"label": "no_data", "dates": [], "volume": [], "amount": [], "byIndex": {}, "count": 0}
    rows = query(conn, "SELECT b.ts::date::text AS ts, b.volume, b.amount, i.index_name FROM bar b JOIN instrument i ON i.code=b.code "
        "WHERE b.freq='1d' AND b.ts>=%s AND i.in_pool=1", (dates[0],)).fetchall()
    vol, amt = {d: Decimal(0) for d in dates}, {d: Decimal(0) for d in dates}
    by_idx: dict[str, dict[str, Decimal]] = {k: {d: Decimal(0) for d in dates} for k in config.INDEX_ORDER}
    # 先按原始精度累计，再统一换算单位，避免逐只取整放大误差。
    for r in rows:
        vol[r["ts"]] += r["volume"] or 0
        amt[r["ts"]] += r["amount"] or 0
        if r["index_name"] in by_idx:
            by_idx[r["index_name"]][r["ts"]] += r["amount"] or 0
    return {
        "label": "真实数据", "dates": dates,
        "volume": [_fen_to_yishou(vol[d]) for d in dates],
        "amount": [_yuan_to_yi(amt[d]) for d in dates],
        "byIndex": {k: [_yuan_to_yi(v) for v in m.values()] for k, m in by_idx.items()},
        "indexOrder": config.INDEX_ORDER,
        "count": len(list_pool(conn)),
    }


def pool_minute(conn: Connection, day_offset: int = 0) -> dict:
    """按已有分钟数据日期倒序选日，汇总同一分钟的成交量额，越界返回空序列。"""
    dates = [r["d"] for r in query(conn, "SELECT DISTINCT ts::date::text d FROM bar WHERE freq='1m' ORDER BY d DESC LIMIT 5").fetchall()]
    if day_offset >= len(dates):
        return {"label": "no_data", "date": None, "bars": [], "count": 0}
    d = dates[day_offset]
    rows = query(conn, "SELECT to_char(ts, 'HH24:MI') t, SUM(volume) v, SUM(amount) a FROM bar WHERE freq='1m' AND ts::date=%s GROUP BY t ORDER BY t",
        (d,)).fetchall()
    return {"label": "真实数据", "date": d,
            "bars": [{"t": r["t"], "volume": _fen_to_yishou(r["v"]), "amount": _yuan_to_yi(r["a"])} for r in rows],
            "count": len(list_pool(conn))}


def pool_flow(conn: Connection, n: int = 60) -> dict:
    """汇总有覆盖记录的日期，返回每日估算金额（亿元）及参与汇总的记录数。"""
    dates = [r["d"] for r in query(conn, "SELECT DISTINCT trade_date::text d FROM flow_daily WHERE cover=1 ORDER BY d DESC LIMIT %s", (n,)).fetchall()][::-1]
    if not dates:
        return {"label": "no_data", "dates": [], "flow": [], "cover": [], "count": 0, "retainFrom": None}
    rows = query(conn, "SELECT trade_date::text AS trade_date, flow FROM flow_daily WHERE cover=1 AND trade_date>=%s ORDER BY trade_date", (dates[0],)).fetchall()
    flow = {d: Decimal(0) for d in dates}
    cover = {d: 0 for d in dates}
    for r in rows:
        flow[r["trade_date"]] += r["flow"] or 0
        cover[r["trade_date"]] += 1
    retain = query(conn, "SELECT MIN(trade_date)::text m FROM share_daily").fetchone()["m"]
    return {"label": "真实数据", "dates": dates, "flow": [_yuan_to_yi(flow[d]) for d in dates],
            "cover": [cover[d] for d in dates], "count": len(list_pool(conn)), "retainFrom": retain}


def daily_bars(conn: Connection, code: str, n: int = 120) -> dict:
    """按时间升序返回最近 n 条日线，成交量用万手、成交额用亿元。"""
    rows = query(conn, "SELECT ts::date::text AS ts, open, high, low, close, volume, amount FROM bar WHERE freq='1d' AND code=%s ORDER BY ts DESC LIMIT %s",
        (code, n)).fetchall()[::-1]
    return {"code": code, "label": "真实数据", "dates": [r["ts"] for r in rows],
            "bars": [{"open": _number(r["open"]), "high": _number(r["high"]), "low": _number(r["low"]), "close": _number(r["close"]),
                      "volume": _fen_to_yishou(r["volume"]), "amount": _yuan_to_yi(r["amount"])} for r in rows]}


def minute_bars(conn: Connection, code: str, day_offset: int = 0) -> dict:
    """按该基金有记录的日期倒序选日，返回按分钟排列的价格和成交量额。"""
    dates = [r["d"] for r in query(conn, "SELECT DISTINCT ts::date::text d FROM bar WHERE freq='1m' AND code=%s ORDER BY d DESC LIMIT 5", (code,)).fetchall()]
    if day_offset >= len(dates):
        return {"code": code, "label": "no_data", "date": None, "bars": []}
    d = dates[day_offset]
    rows = query(conn, "SELECT ts::date::text AS ts, open, high, low, close, volume, amount FROM bar WHERE freq='1m' AND code=%s AND ts::date=%s ORDER BY ts",
        (code, d)).fetchall()
    return {"code": code, "label": "真实数据", "date": d,
            "bars": [{"t": r["ts"][11:16], "price": _number(r["close"]), "volume": _fen_to_yishou(r["volume"]),
                      "amount": _yuan_to_yi(r["amount"])} for r in rows]}


def share_nav(conn: Connection, code: str) -> dict:
    """以非空份额记录为日期轴匹配同日净值，返回亿份和元每份，缺失净值留空。"""
    sh = query(conn, "SELECT trade_date::text AS trade_date, shares FROM share_daily WHERE code=%s AND shares IS NOT NULL ORDER BY trade_date", (code,)).fetchall()
    # 以份额行作为横轴，同日多来源行会保留，展示天数可能包含重复日期。
    nv = query(conn, "SELECT trade_date::text AS trade_date, nav FROM nav_daily WHERE code=%s AND nav IS NOT NULL ORDER BY trade_date", (code,)).fetchall()
    nav_map = {r["trade_date"]: r["nav"] for r in nv}
    # 以份额日期为主轴，对齐净值
    dates = [r["trade_date"] for r in sh]
    return {"code": code, "label": "真实数据", "dates": dates, "shares": [_fen_to_yi(r["shares"]) for r in sh],
            "nav": [_number(nav_map.get(d)) for d in dates], "retainFrom": dates[0] if dates else None,
            "shareDays": len(dates), "navDays": sum(1 for d in dates if d in nav_map)}


def flow(conn: Connection, code: str) -> dict:
    """读取当前算法版本的净申赎，按页面亿元精度生成序列和窗口汇总。"""
    rows = query(conn, "SELECT f.trade_date::text AS trade_date, f.flow, f.cover FROM flow_daily f WHERE f.code=%s AND f.method=%s ORDER BY f.trade_date",
        (code, config.FLOW_METHOD_VERSION)).fetchall()
    values = [r["flow"] if r["cover"] else None for r in rows]
    # 页面统一按亿元展示：序列与汇总值使用同一单位
    values_yi = [_yuan_to_yi(v) for v in values]
    s = flow_summaries(values_yi)
    return {"code": code, "label": "真实数据", "dates": [r["trade_date"] for r in rows],
            "flow": values_yi,
            "today": _win(s["today"]), "yesterday": _win(s["yesterday"]), "d5": _win(s["d5"]), "d20": _win(s["d20"]),
            "retainFrom": rows[1]["trade_date"] if len(rows) > 1 else None}


def _win(w: dict) -> dict:
    """格式化窗口合计并保留有效天数，区分无数据和净额为零。"""
    return {"value": round(w["value"], 2) if w["value"] is not None else None, "days": w["days"], "window": w["window"]}


def ingest_runs(conn: Connection, limit: int = 20) -> list[dict]:
    """读取最近的任务日志，将数据库日期与起止时间转换为接口字符串。"""
    rows = query(conn, "SELECT id, job, target_date, source, status, rows, note, started_at, finished_at FROM ingest_run ORDER BY id DESC LIMIT %s",
        (limit,)).fetchall()
    return [{**dict(r), "target_date": r["target_date"].isoformat(),
             **{key: r[key].strftime("%Y-%m-%d %H:%M:%S") if r[key] else None
                for key in ("started_at", "finished_at")}} for r in rows]


def pool_table(conn: Connection) -> list[dict]:
    """持仓池清单：含最新报价、份额与流量汇总。"""
    out = []
    for e in list_pool(conn):
        q = quote(conn, e["code"])
        f = flow(conn, e["code"])
        sn = share_nav(conn, e["code"])
        last_share = next((v for v in reversed(sn["shares"]) if v is not None), None)
        prev_share = next((v for v in reversed(sn["shares"][:-1]) if v is not None), None) if len(sn["shares"]) > 1 else None
        d_share = last_share - prev_share if last_share is not None and prev_share is not None else None
        out.append({**e, "quote": q, "flow": f, "lastShare": last_share, "shareChange": round(d_share, 4) if d_share is not None else None})
    return out

"""查询层：把 SQLite 数据组装为 API 返回结构。与原型 DAO 的字段对齐，前端可直接替换。"""
from __future__ import annotations

import sqlite3
from datetime import datetime

from .. import config
from ..calendar import is_trading_day, last_completed_trading_day
from ..flows import flow_summaries


def _yuan_to_yi(v: float | None) -> float | None:
    return round(v / 1e8, 2) if v is not None else None


def _fen_to_yishou(v: float | None) -> float | None:
    """入库单位是手；页面按万手展示。"""
    return round(v / 1e4, 2) if v is not None else None


def _fen_to_yi(v: float | None) -> float | None:
    """份额入库单位是份；页面按亿份展示。"""
    return round(v / 1e8, 4) if v is not None else None


def _meta(conn: sqlite3.Connection) -> dict:
    row = conn.execute("SELECT MAX(ts) d FROM bar WHERE freq='1d'").fetchone()
    last = row["d"] if row else None
    runs = conn.execute("SELECT status, COUNT(*) n FROM ingest_run WHERE finished_at IS NOT NULL GROUP BY status").fetchall()
    # 数据新鲜度：最新数据日 vs 应有交易日，按交易日历计滞后天数
    expected = last_completed_trading_day(conn)
    stale_days = None
    stale_level = "unknown"
    if last:
        cur = last
        stale_days = 0
        for _ in range(60):
            nxt = conn.execute(
                "SELECT MIN(trade_date) d FROM trading_calendar WHERE market='SH' AND is_open=1 AND trade_date>?",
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


def list_pool(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute("SELECT code, name, index_name, holders FROM instrument WHERE in_pool=1 ORDER BY code").fetchall()
    import json
    out = []
    for r in rows:
        out.append({"code": r["code"], "name": r["name"], "index": r["index_name"], "holders": json.loads(r["holders"] or "[]")})
    # 按指数顺序排序，同指数内按代码
    order = {k: i for i, k in enumerate(config.INDEX_ORDER)}
    out.sort(key=lambda x: (order.get(x["index"], 99), x["code"]))
    return out


def _pct(a: float | None, b: float | None) -> float | None:
    return round((a / b - 1) * 100, 2) if a is not None and b else None


def quote(conn: sqlite3.Connection, code: str) -> dict:
    """最新报价：优先盘中快照，否则用最后一根日线。"""
    q = conn.execute("SELECT * FROM quote_latest WHERE code=?", (code,)).fetchone()
    d1 = conn.execute("SELECT ts, close, volume, amount FROM bar WHERE freq='1d' AND code=? ORDER BY ts DESC LIMIT 2", (code,)).fetchall()
    if q and q["price"] is not None:
        return {"code": code, "price": q["price"], "prevClose": q["prev_close"], "pct": q["pct"], "iopv": q["iopv"],
                "premium": q["premium"], "volume": _fen_to_yishou(q["volume"]), "amount": _yuan_to_yi(q["amount"]),
                "quoteTime": q["quote_time"] or q["fetched_at"], "source": q["source"], "status": q["status"]}
    if len(d1) >= 1:
        cur = d1[0]
        prev = d1[1]["close"] if len(d1) >= 2 else None
        return {"code": code, "price": cur["close"], "prevClose": prev, "pct": _pct(cur["close"], prev), "iopv": None, "premium": None,
                "volume": _fen_to_yishou(cur["volume"]), "amount": _yuan_to_yi(cur["amount"]), "quoteTime": cur["ts"] + " 15:00:00",
                "source": "daily_bar", "status": "ok"}
    return {"code": code, "price": None, "prevClose": None, "pct": None, "iopv": None, "premium": None, "volume": None,
            "amount": None, "quoteTime": None, "source": None, "status": "missing"}


def pool_daily(conn: sqlite3.Connection, n: int = 60) -> dict:
    dates = [r["d"] for r in conn.execute(
        "SELECT DISTINCT ts d FROM bar WHERE freq='1d' ORDER BY ts DESC LIMIT ?", (n,)).fetchall()][::-1]
    if not dates:
        return {"label": "no_data", "dates": [], "volume": [], "amount": [], "byIndex": {}, "count": 0}
    rows = conn.execute(
        "SELECT b.ts, b.volume, b.amount, i.index_name FROM bar b JOIN instrument i ON i.code=b.code "
        "WHERE b.freq='1d' AND b.ts>=? AND i.in_pool=1", (dates[0],)).fetchall()
    vol, amt = {d: 0.0 for d in dates}, {d: 0.0 for d in dates}
    by_idx: dict[str, dict[str, float]] = {k: {d: 0.0 for d in dates} for k in config.INDEX_ORDER}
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


def pool_minute(conn: sqlite3.Connection, day_offset: int = 0) -> dict:
    dates = [r["d"] for r in conn.execute(
        "SELECT DISTINCT substr(ts,1,10) d FROM bar WHERE freq='1m' ORDER BY ts DESC LIMIT 5").fetchall()]
    if day_offset >= len(dates):
        return {"label": "no_data", "date": None, "bars": [], "count": 0}
    d = dates[day_offset]
    rows = conn.execute(
        "SELECT substr(ts,12,5) t, SUM(volume) v, SUM(amount) a FROM bar WHERE freq='1m' AND ts LIKE ? GROUP BY t ORDER BY t",
        (d + " %",)).fetchall()
    return {"label": "真实数据", "date": d,
            "bars": [{"t": r["t"], "volume": _fen_to_yishou(r["v"]), "amount": _yuan_to_yi(r["a"])} for r in rows],
            "count": len(list_pool(conn))}


def pool_flow(conn: sqlite3.Connection, n: int = 60) -> dict:
    dates = [r["d"] for r in conn.execute(
        "SELECT DISTINCT trade_date d FROM flow_daily WHERE cover=1 ORDER BY d DESC LIMIT ?", (n,)).fetchall()][::-1]
    if not dates:
        return {"label": "no_data", "dates": [], "flow": [], "cover": [], "count": 0, "retainFrom": None}
    rows = conn.execute(
        "SELECT trade_date, flow FROM flow_daily WHERE cover=1 AND trade_date>=? ORDER BY trade_date", (dates[0],)).fetchall()
    flow = {d: 0.0 for d in dates}
    cover = {d: 0 for d in dates}
    for r in rows:
        flow[r["trade_date"]] += r["flow"] or 0
        cover[r["trade_date"]] += 1
    retain = conn.execute("SELECT MIN(trade_date) m FROM share_daily").fetchone()["m"]
    return {"label": "真实数据", "dates": dates, "flow": [_yuan_to_yi(flow[d]) for d in dates],
            "cover": [cover[d] for d in dates], "count": len(list_pool(conn)), "retainFrom": retain}


def daily_bars(conn: sqlite3.Connection, code: str, n: int = 120) -> dict:
    rows = conn.execute(
        "SELECT ts, open, high, low, close, volume, amount FROM bar WHERE freq='1d' AND code=? ORDER BY ts DESC LIMIT ?",
        (code, n)).fetchall()[::-1]
    return {"code": code, "label": "真实数据", "dates": [r["ts"] for r in rows],
            "bars": [{"open": r["open"], "high": r["high"], "low": r["low"], "close": r["close"],
                      "volume": _fen_to_yishou(r["volume"]), "amount": _yuan_to_yi(r["amount"])} for r in rows]}


def minute_bars(conn: sqlite3.Connection, code: str, day_offset: int = 0) -> dict:
    dates = [r["d"] for r in conn.execute(
        "SELECT DISTINCT substr(ts,1,10) d FROM bar WHERE freq='1m' AND code=? ORDER BY ts DESC LIMIT 5", (code,)).fetchall()]
    if day_offset >= len(dates):
        return {"code": code, "label": "no_data", "date": None, "bars": []}
    d = dates[day_offset]
    rows = conn.execute(
        "SELECT ts, open, high, low, close, volume, amount FROM bar WHERE freq='1m' AND code=? AND ts LIKE ? ORDER BY ts",
        (code, d + " %")).fetchall()
    return {"code": code, "label": "真实数据", "date": d,
            "bars": [{"t": r["ts"][11:16], "price": r["close"], "volume": _fen_to_yishou(r["volume"]),
                      "amount": _yuan_to_yi(r["amount"])} for r in rows]}


def share_nav(conn: sqlite3.Connection, code: str) -> dict:
    sh = conn.execute("SELECT trade_date, shares FROM share_daily WHERE code=? AND shares IS NOT NULL ORDER BY trade_date", (code,)).fetchall()
    nv = conn.execute("SELECT trade_date, nav FROM nav_daily WHERE code=? AND nav IS NOT NULL ORDER BY trade_date", (code,)).fetchall()
    nav_map = {r["trade_date"]: r["nav"] for r in nv}
    # 以份额日期为主轴，对齐净值
    dates = [r["trade_date"] for r in sh]
    return {"code": code, "label": "真实数据", "dates": dates, "shares": [_fen_to_yi(r["shares"]) for r in sh],
            "nav": [nav_map.get(d) for d in dates], "retainFrom": dates[0] if dates else None,
            "shareDays": len(dates), "navDays": sum(1 for d in dates if d in nav_map)}


def flow(conn: sqlite3.Connection, code: str) -> dict:
    rows = conn.execute(
        "SELECT f.trade_date, f.flow, f.cover FROM flow_daily f WHERE f.code=? AND f.method=? ORDER BY f.trade_date",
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
    return {"value": round(w["value"], 2) if w["value"] is not None else None, "days": w["days"], "window": w["window"]}


def ingest_runs(conn: sqlite3.Connection, limit: int = 20) -> list[dict]:
    rows = conn.execute(
        "SELECT id, job, target_date, source, status, rows, note, started_at, finished_at FROM ingest_run ORDER BY id DESC LIMIT ?",
        (limit,)).fetchall()
    return [dict(r) for r in rows]


def pool_table(conn: sqlite3.Connection) -> list[dict]:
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

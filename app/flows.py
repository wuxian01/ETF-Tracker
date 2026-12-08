"""净申赎估算与派生指标。

口径（技术方案第 04 节）：
  flow(T) = (shares(T) - shares(T-1)) × nav(T)
  - T-1 为相邻可比交易日；拆分、合并、清算、首日无基期不直接当作净申赎
  - 缺同日净值或上日份额 → 留空（cover=0），缺日差分不得当成单日流量
  - 入库单位：shares 份、nav 元/份 → flow 元；页面按亿元展示
"""
from __future__ import annotations

import sqlite3

from . import config
from .store import now_iso, transaction


def _latest_source_series(rows: list[sqlite3.Row]) -> dict[str, float | None]:
    """同日多来源时取 ingested_at 最新的一条，保证可重算。"""
    best: dict[str, tuple[str, float | None]] = {}
    for r in rows:
        cur = best.get(r["trade_date"])
        if cur is None or r["ingested_at"] > cur[0]:
            best[r["trade_date"]] = (r["ingested_at"], r["shares"])
    return {d: v for d, (t, v) in best.items()}


def compute_flow_for_code(conn: sqlite3.Connection, code: str) -> list[dict]:
    shares = _latest_source_series(conn.execute(
        "SELECT trade_date, shares, ingested_at FROM share_daily WHERE code=?", (code,)).fetchall())
    navs = {r["trade_date"]: r["nav"] for r in conn.execute(
        "SELECT trade_date, nav FROM nav_daily WHERE code=?", (code,)).fetchall()}
    dates = sorted(shares.keys())
    out: list[dict] = []
    for i, d in enumerate(dates):
        prev = dates[i - 1] if i > 0 else None
        s, s_prev, nav = shares[d], shares.get(prev) if prev else None, navs.get(d)
        if s is None or s_prev is None or nav is None or prev is None:
            out.append({"trade_date": d, "flow": None, "cover": 0})
            continue
        # 相邻可比交易日：两份额日之间的自然日间隔超过 7 天视为可能跨节假日仍可比，
        # 但若中间存在交易日则说明缺日，不当作单日流量
        gap_open = conn.execute(
            "SELECT COUNT(*) FROM trading_calendar WHERE market IN ('SH','SZ') AND trade_date>? AND trade_date<? AND is_open=1",
            (prev, d)).fetchone()[0]
        if gap_open > 0:
            out.append({"trade_date": d, "flow": None, "cover": 0})
            continue
        out.append({"trade_date": d, "flow": (s - s_prev) * nav, "cover": 1})
    return out


def recompute_flow(conn: sqlite3.Connection, codes: list[str] | None = None) -> dict[str, int]:
    """重算指定代码（默认持仓池）的净申赎，写入 flow_daily。返回 {code: 有效条数}。"""
    codes = codes or config.pool_codes()
    method = config.FLOW_METHOD_VERSION
    result: dict[str, int] = {}
    ts = now_iso()
    with transaction(conn):
        for code in codes:
            rows = compute_flow_for_code(conn, code)
            conn.execute("DELETE FROM flow_daily WHERE code=? AND method=?", (code, method))
            conn.executemany(
                "INSERT INTO flow_daily(code, trade_date, flow, cover, method, computed_at) VALUES(?,?,?,?,?,?)",
                [(code, r["trade_date"], r["flow"], r["cover"], method, ts) for r in rows],
            )
            result[code] = sum(r["cover"] for r in rows)
    return result


def window_sum(values: list[float | None], n: int) -> dict:
    """近 n 个交易日求和；返回 value 与有效天数。窗口不全时 days < n。"""
    tail = [v for v in values[-n:] if v is not None]
    total = sum(tail)
    return {"value": total if tail else None, "days": len(tail), "window": n}


def flow_summaries(flows: list[float | None]) -> dict:
    """flows 按交易日升序。返回今日/昨日/近5/近20 的汇总，供表格与 KPI 使用。"""
    return {
        "today": window_sum(flows, 1),
        "yesterday": window_sum(flows[:-1], 1) if len(flows) > 1 else {"value": None, "days": 0, "window": 1},
        "d5": window_sum(flows, 5),
        "d20": window_sum(flows, 20),
    }

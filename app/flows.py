"""净申赎估算与派生指标。

口径（技术方案第 04 节）：
  flow(T) = (shares(T) - shares(T-1)) × nav(T)
  - T-1 为相邻可比交易日；拆分、合并、清算、首日无基期不直接当作净申赎
  - 缺同日净值或上日份额 → 留空（cover=0），缺日差分不得当成单日流量
  - 入库单位：shares 份、nav 元/份 → flow 元；页面按亿元展示
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import Connection, RowMapping

from . import config
from .store import now_iso, query, transaction


def _latest_source_series(rows: list[RowMapping]) -> dict[str, Decimal | None]:
    """同日多来源时取 ingested_at 最新的一条，保证可重算。"""
    best: dict[str, tuple[datetime, Decimal | None]] = {}
    for r in rows:
        cur = best.get(r["trade_date"])
        if cur is None or r["ingested_at"] > cur[0]:
            best[r["trade_date"]] = (r["ingested_at"], r["shares"])
    return {d: v for d, (t, v) in best.items()}


def compute_flow_for_code(conn: Connection, code: str) -> list[dict]:
    """按份额日期估算单只基金的净申赎（元），缺基期、净值或中间交易日数据时标为未覆盖。"""
    shares = _latest_source_series(query(conn, "SELECT trade_date::text AS trade_date, shares, ingested_at FROM share_daily WHERE code=%s", (code,)).fetchall())
    navs = {r["trade_date"]: r["nav"] for r in query(conn, "SELECT trade_date::text AS trade_date, nav FROM nav_daily WHERE code=%s", (code,)).fetchall()}
    dates = sorted(shares.keys())
    out: list[dict] = []
    for i, d in enumerate(dates):
        # 相邻的份额记录只是候选基期，是否跨过缺失的交易日还要核对日历。
        prev = dates[i - 1] if i > 0 else None
        s, s_prev, nav = shares[d], shares.get(prev) if prev else None, navs.get(d)
        if s is None or s_prev is None or nav is None or prev is None:
            out.append({"trade_date": d, "flow": None, "cover": 0})
            continue
        # 长假可能拉长自然日间隔，因此只检查两次披露之间是否有开市记录。
        # 若有开市记录，跨多日的差额无法归属单个交易日。
        gap_open = query(conn, "SELECT COUNT(*) AS gaps FROM trading_calendar WHERE market IN ('SH','SZ') AND trade_date>%s AND trade_date<%s AND is_open=1",
            (prev, d)).fetchone()["gaps"]
        if gap_open > 0:
            out.append({"trade_date": d, "flow": None, "cover": 0})
            continue
        out.append({"trade_date": d, "flow": (s - s_prev) * nav, "cover": 1})
    return out


def recompute_flow(conn: Connection, codes: list[str] | None = None) -> dict[str, int]:
    """按配置选择计算版本并返回各代码覆盖数，不跨版本替换历史金额。

    默认处理持仓池。v2 必须在读取旧来源之前分流，防止用旧算法写入新版本。
    """
    if config.FLOW_METHOD_VERSION == "v2":
        from .flow_v2 import recompute
        return recompute(conn, codes or config.pool_codes())
    codes = codes or config.pool_codes()
    method = config.FLOW_METHOD_VERSION
    result: dict[str, int] = {}
    ts = now_iso()
    with transaction(conn):
        for code in codes:
            rows = compute_flow_for_code(conn, code)
            conn.exec_driver_sql("DELETE FROM flow_daily WHERE code=%s AND method=%s", (code, method))
            if not rows:
                result[code] = 0
                continue
            conn.exec_driver_sql(
                "INSERT INTO flow_daily(code, trade_date, flow, cover, method, computed_at) VALUES(%s,%s,%s,%s,%s,%s)",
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

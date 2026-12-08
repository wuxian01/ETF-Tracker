"""份额与净值适配器。

实测（2026-12-08，akshare 1.20.74）：
- 沪市份额 fund_etf_scale_sse(date=YYYYMMDD)：可按日期回溯（至少 6 个月），返回全市场当日快照，单位份
- 深市份额 fund_etf_scale_szse()：无日期参数，仅返回最新快照；历史无法回溯，必须每日留存
- 净值 fund_exchange_nav_hist_em(fund=code)：基金净值历史，含单位净值与净值日期

设计：沪市按「目标交易日」拉取以保证所属日期正确；深市只能拉当日并标注 target=拉取日，
所属日期以披露为准，拉取时若非交易日则不写入（避免把旧快照标成新日期）。
"""
from __future__ import annotations

import logging
from datetime import datetime

from .market import RateLimited, _f, _with_retry, throttle

log = logging.getLogger(__name__)


def shares_sse(date_yyyymmdd: str) -> dict[str, dict]:
    """沪市全市场 ETF 份额快照。返回 {code: {trade_date, shares(份)}}。
    注意：中文列名在 itertuples 下会被重命名为位置索引，必须按字典访问。"""
    import akshare as ak
    df = _with_retry(lambda: ak.fund_etf_scale_sse(date=date_yyyymmdd))
    out: dict[str, dict] = {}
    for r in df.to_dict("records"):
        code = str(r["基金代码"]).zfill(6)
        out[code] = {"trade_date": str(r["统计日期"])[:10], "shares": _f(r["基金份额"])}
    return out


def shares_szse() -> dict[str, dict]:
    """深市全市场 ETF 份额最新快照。返回 {code: {shares}}；无所属日期字段。"""
    import akshare as ak
    df = _with_retry(ak.fund_etf_scale_szse)
    out: dict[str, dict] = {}
    for r in df.to_dict("records"):
        code = str(r["基金代码"]).zfill(6)
        out[code] = {"shares": _f(r["基金份额"])}
    return out


def nav_history(code: str) -> list[dict]:
    """基金单位净值历史。返回 [{trade_date, nav}]，按日期升序。"""
    import akshare as ak
    df = _with_retry(lambda: ak.fund_exchange_nav_hist_em(fund=code))
    out = []
    for r in df.to_dict("records"):
        out.append({"trade_date": str(r["净值日期"])[:10], "nav": _f(r["单位净值"])})
    out.sort(key=lambda x: x["trade_date"])
    return out


def _market(code: str) -> str:
    return "SH" if code.startswith(("5", "6")) else "SZ"


def fetch_shares_for(codes: list[str], target_date: str, is_trading_day) -> tuple[list[tuple[str, dict]], str, str | None]:
    """拉取一组代码在 target_date 的份额。
    返回 ([(code, {trade_date, shares})], source, note)。深市仅当日可取。
    """
    ymd = target_date.replace("-", "")
    sh = [c for c in codes if _market(c) == "SH"]
    sz = [c for c in codes if _market(c) == "SZ"]
    results: list[tuple[str, dict]] = []
    note_parts: list[str] = []
    source_parts: list[str] = []

    if sh:
        try:
            snap = shares_sse(ymd)
            for c in sh:
                if c in snap and snap[c]["shares"] is not None:
                    results.append((c, snap[c]))
            source_parts.append("sse")
            throttle()
        except RateLimited:
            raise
        except Exception as e:  # noqa: BLE001
            note_parts.append(f"沪市份额失败: {type(e).__name__}")

    if sz:
        today = datetime.now().strftime("%Y-%m-%d")
        if target_date != today:
            note_parts.append("深市份额仅支持当日快照，历史不可回溯")
        elif not is_trading_day():
            note_parts.append("深市份额：非交易日不写入")
        else:
            try:
                snap = shares_szse()
                for c in sz:
                    if c in snap and snap[c]["shares"] is not None:
                        results.append((c, {**snap[c], "trade_date": target_date}))
                source_parts.append("szse")
                throttle()
            except RateLimited:
                raise
            except Exception as e:  # noqa: BLE001
                note_parts.append(f"深市份额失败: {type(e).__name__}")

    return results, "+".join(source_parts) or "none", "；".join(note_parts) or None

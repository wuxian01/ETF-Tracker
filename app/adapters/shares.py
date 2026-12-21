"""份额与净值适配器。

实测（2026-12-12，akshare 1.20.74）：
- 沪市份额 fund_etf_scale_sse(date=YYYYMMDD)：可按日期回溯（至少 6 个月），返回全市场当日快照，单位份
- 深市份额 fund_scale_daily_szse(start_date, end_date, symbol='ETF')：深交所日频数据，
  可回溯 6 个月；另有 fund_etf_scale_szse() 仅最新快照，两者同一口径（实测 781 只完全一致）
- 深市基金规模接口日期跨度不得超过 6 个月，超出返回空表
- 净值 fund_exchange_nav_hist_em(fund, start_date, end_date)：支持日期区间，可增量拉取

设计：沪深均按「目标交易日」拉取以保证所属日期正确；深市在目标日非最新交易日时
走历史日频接口，最新交易日可走快照接口作降级。非交易日不写入，避免把旧快照标成新日期。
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
    # 按指定日期重试沪市全市场份额查询。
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


def shares_szse_history(date_yyyymmdd: str) -> dict[str, dict]:
    """深交所日频份额历史。返回 {code: {trade_date, shares}}，可回溯约 6 个月。

    与 shares_szse() 快照口径一致（实测 781 只基金份额完全相同），
    但带「日期」字段，可按目标交易日精确入库，因此深市份额不再依赖当日留存。
    """
    import akshare as ak
    # 深市历史请求固定起止日期，避免用最新快照替代历史值。
    df = _with_retry(lambda: ak.fund_scale_daily_szse(
        start_date=date_yyyymmdd, end_date=date_yyyymmdd, symbol="ETF"))
    out: dict[str, dict] = {}
    for r in df.to_dict("records"):
        code = str(r["基金代码"]).zfill(6)
        out[code] = {"trade_date": str(r["日期"])[:10], "shares": _f(r["基金份额"])}
    return out


def nav_history(code: str, start_date: str | None = None, end_date: str | None = None) -> list[dict]:
    """基金单位净值历史。返回 [{trade_date, nav}]，按日期升序。

    start_date/end_date 为 YYYYMMDD；传入时走接口区间查询，日更只拉近几日，
    避免每天全量拉 400 天。不传则保留全量行为（首建库用）。
    """
    import akshare as ak
    kw = {"fund": code}
    if start_date:
        kw["start_date"] = start_date
    if end_date:
        kw["end_date"] = end_date
    # 重试时沿用同一基金及净值查询条件。
    df = _with_retry(lambda: ak.fund_exchange_nav_hist_em(**kw))
    out = []
    for r in df.to_dict("records"):
        out.append({"trade_date": str(r["净值日期"])[:10], "nav": _f(r["单位净值"])})
    # 用交易日期作排序键，保证窗口从旧到新。
    out.sort(key=lambda x: x["trade_date"])
    return out


def _market(code: str) -> str:
    """按基金代码前缀选择沪市 SH 或深市 SZ 的份额查询接口。"""
    return "SH" if code.startswith(("5", "6")) else "SZ"


def fetch_shares_for(codes: list[str], target_date: str, is_trading_day) -> tuple[list[tuple[str, dict]], str, str | None]:
    """拉取一组代码在 target_date 的份额。

    返回 ([(code, {trade_date, shares})], source, note)。
    沪深均按目标交易日取数：沪市走 sse(date)，深市走深交所日频历史接口。
    非交易日不写入，避免把旧快照标成新日期。
    """
    ymd = target_date.replace("-", "")
    sh = [c for c in codes if _market(c) == "SH"]
    sz = [c for c in codes if _market(c) == "SZ"]
    results: list[tuple[str, dict]] = []
    note_parts: list[str] = []
    source_parts: list[str] = []

    if not is_trading_day(target_date):
        return results, "none", "非交易日不写入"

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
        try:
            hist = shares_szse_history(ymd)
            got = 0
            for c in sz:
                if c in hist and hist[c]["shares"] is not None:
                    results.append((c, hist[c]))
                    got += 1
            if got:
                source_parts.append("szse")
            else:
                note_parts.append("深市日频无目标日数据")
            throttle()
        except RateLimited:
            raise
        except Exception as e:  # noqa: BLE001
            note_parts.append(f"深市份额失败: {type(e).__name__}")

    return results, "+".join(source_parts) or "none", "；".join(note_parts) or None

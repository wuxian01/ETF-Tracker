"""行情适配器：日线 / 分钟线 / 快照。统一输出字段与单位。

单位约定（入库基准）：volume 手（1 手 = 100 份）、amount 元。
各源原始单位不同，在适配器内归一：
- 新浪 fund_etf_hist_sina: volume 份、amount 元
- 东财 fund_etf_hist_em:     volume 手、amount 元
- 东财 fund_etf_hist_min_em: volume 手（部分版本为股，按 amount/volume 校验）、amount 元

东财 push2 接口有限流，日线以新浪为主源、东财为备选；分钟线仅有东财。
"""
from __future__ import annotations

import logging
import time
from typing import Callable

from .. import config

log = logging.getLogger(__name__)


class RateLimited(Exception):
    """上游限流。调用方应退避，不要立即重试。"""


def _with_retry(fn: Callable, attempts: int = 3, base_delay: float = 2.0):
    """有界重试 + 指数退避；限流异常直接上抛不重试。"""
    last = None
    for i in range(attempts):
        try:
            return fn()
        except RateLimited:
            raise
        except Exception as e:  # noqa: BLE001
            last = e
            if "rate" in str(e).lower() or "限流" in str(e) or "断开" in str(e):
                raise RateLimited(str(e)) from e
            if i < attempts - 1:
                time.sleep(base_delay * (2 ** i))
    raise last  # type: ignore[misc]


def _sina_symbol(code: str) -> str:
    """给基金代码补上新浪接口要求的小写市场前缀。"""
    return ("sh" if code.startswith(("5", "6")) else "sz") + code


# ---------------- 日线 ----------------

def daily_bars_sina(code: str) -> list[dict]:
    """新浪日线（主源）。返回按日期升序的 bar 列表。"""
    import akshare as ak
    # 每次重试重新请求新浪日线，避免复用上次失败的响应。
    df = _with_retry(lambda: ak.fund_etf_hist_sina(symbol=_sina_symbol(code)))
    out = []
    for r in df.itertuples(index=False):
        vol_shares = float(r.volume) if r.volume == r.volume else None  # NaN 检查
        out.append({
            "ts": str(r.date)[:10],
            "open": float(r.open), "high": float(r.high), "low": float(r.low), "close": float(r.close),
            "volume": vol_shares / 100 if vol_shares is not None else None,  # 份 -> 手
            "amount": float(r.amount) if r.amount == r.amount else None,
        })
    return out


def daily_bars_em(code: str, start: str, end: str) -> list[dict]:
    """东财日线（备选）。start/end 为 YYYYMMDD。"""
    import akshare as ak
    # 将查询区间和复权参数绑定到同一次东财日线请求。
    df = _with_retry(lambda: ak.fund_etf_hist_em(symbol=code, period="daily", start_date=start, end_date=end, adjust=""))
    out = []
    for r in df.itertuples(index=False):
        out.append({
            "ts": str(r.日期)[:10],
            "open": float(r.开盘), "high": float(r.最高), "low": float(r.最低), "close": float(r.收盘),
            "volume": float(r.成交量), "amount": float(r.成交额),
        })
    return out


def daily_bars(code: str, start: str | None = None, end: str | None = None) -> tuple[list[dict], str]:
    """日线：新浪优先，失败降级东财。返回 (bars, source)。"""
    try:
        return daily_bars_sina(code), "sina"
    except Exception as e:  # noqa: BLE001
        log.warning("新浪日线失败 %s: %s，降级东财", code, e)
    from datetime import date
    end = end or date.today().strftime("%Y%m%d")
    start = start or "20150101"
    bars = daily_bars_em(code, start, end)
    return bars, "eastmoney"


# ---------------- 分钟线 ----------------

def minute_bars_em(code: str, period: str = "1", adjust: str = "") -> list[dict]:
    """东财分钟线（唯一源）。仅近 5 个交易日，不复权。返回 ts='YYYY-MM-DD HH:MM'。"""
    import akshare as ak
    # 重试时重新获取东财分钟行情。
    df = _with_retry(lambda: ak.fund_etf_hist_min_em(symbol=code, start_date="1979-09-01 09:32:00", end_date="2038-12-31 15:00:00", period=period, adjust=adjust))
    out = []
    for r in df.itertuples(index=False):
        ts = str(r.时间)
        vol = float(r.成交量)
        amt = float(r.成交额) if r.成交额 == r.成交额 else None
        close = float(r.收盘)
        # 单位自检：若 amount/volume 远大于 close，说明 volume 为份而非手
        if amt and vol and close and amt / vol > close * 5:
            vol = vol / 100
        out.append({"ts": ts[:16], "open": float(r.开盘), "high": float(r.最高), "low": float(r.最低), "close": close, "volume": vol, "amount": amt})
    return out


def minute_bars(code: str) -> tuple[list[dict], str]:
    """返回东财分钟行情和来源标识，采集异常交给任务层处理。"""
    return minute_bars_em(code), "eastmoney"


# ---------------- 快照 ----------------

def spot_quotes(codes: list[str]) -> tuple[list[dict], str]:
    """盘中快照：东财 fund_etf_spot_em（限流时抛 RateLimited）。"""
    import akshare as ak
    # 重试整张行情快照，成功后再筛选持仓池。
    df = _with_retry(lambda: ak.fund_etf_spot_em())
    want = set(codes)
    out = []
    for r in df.itertuples(index=False):
        code = str(r.代码)
        if code not in want:
            continue
        out.append({
            "code": code, "price": _f(r.最新价), "prev_close": _f(r.昨收), "pct": _f(r.涨跌幅),
            "volume": _f(r.成交量), "amount": _f(r.成交额),
            "quote_time": str(getattr(r, "更新时间", getattr(r, "时间", "")) or ""),
        })
    return out, "eastmoney"


def _f(v) -> float | None:
    """将行情字段转成浮点数，无法解析或为 NaN 时返回空值。"""
    try:
        f = float(v)
        return None if f != f else f
    except (TypeError, ValueError):
        return None


def throttle() -> None:
    """按配置的秒数暂停当前线程，限制连续请求的频率。"""
    time.sleep(config.REQUEST_INTERVAL_SEC)

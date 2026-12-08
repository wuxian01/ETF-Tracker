"""采集任务：每个任务对应一条 ingest_run，流程统一为
拉取 → 落原始 → 校验 → 事务 upsert → 记录状态。失败不用旧值覆盖，不补零。"""
from __future__ import annotations

import json
import logging
import sqlite3
from datetime import date, datetime, timedelta

from .. import config, raw_store, store, writers
from ..adapters import market, shares as shares_adapter
from ..flows import recompute_flow
from ..calendar import is_trading_day, last_completed_trading_day, recent_trading_days
from . import validate

log = logging.getLogger(__name__)


def _fmt(d: date) -> str:
    return d.strftime("%Y%m%d")


# ---------------- 基础数据 ----------------

def sync_instruments(conn: sqlite3.Connection) -> int:
    """把持仓池写入 instrument 表。"""
    rows = []
    for code, m in config.POOL.items():
        rows.append({
            "code": code, "name": m["name"], "market": "SH" if code.startswith("5") else "SZ",
            "index_name": m["index"], "in_pool": 1, "holders": m["holders"], "listed_date": None,
        })
    with store.transaction(conn):
        n = writers.upsert_instruments(conn, rows)
    return n


# ---------------- 日线 ----------------

def ingest_daily_bars(conn: sqlite3.Connection, codes: list[str] | None = None, lookback_days: int = 30) -> dict:
    """日线：全量拉取（新浪返回全部历史），按 lookback_days 限制入库范围。"""
    codes = codes or config.pool_codes()
    batch = store.new_batch_id()
    target = last_completed_trading_day(conn)
    run_id = writers.start_run(conn, "daily_bars", target, "sina/eastmoney", batch)
    since = (date.today() - timedelta(days=lookback_days)).isoformat()
    total, rejected_all, errors = 0, [], []
    sources = set()
    for code in codes:
        try:
            bars, src = market.daily_bars(code)
            sources.add(src)
            market.throttle()
            raw_store.save_raw("daily_bars", code, batch, bars[:5], src)  # 原始样本，控制体积
            checked = validate.check_bars(bars, "1d")
            rejected_all += [{"code": code, **r} for r in checked["rejected"]]
            rows = [b for b in checked["ok"] if b["ts"] >= since]
            with store.transaction(conn):
                writers.upsert_bars(conn, code, "1d", rows, src)
            total += len(rows)
        except market.RateLimited as e:
            errors.append(f"{code}: 限流 {e}")
            log.warning("日线限流 %s，停止本轮", code)
            break
        except Exception as e:  # noqa: BLE001
            errors.append(f"{code}: {type(e).__name__} {e}")
    status = "ok" if not errors else ("partial" if total else "failed")
    note = None
    if rejected_all:
        note = f"拒绝 {len(rejected_all)} 行"
    if errors:
        note = (note + "；" if note else "") + "；".join(errors)[:500]
    with store.transaction(conn):
        writers.finish_run(conn, run_id, status, total, note)
    return {"status": status, "rows": total, "rejected": rejected_all, "errors": errors, "sources": sorted(sources)}


# ---------------- 分钟线 ----------------

def ingest_minute_bars(conn: sqlite3.Connection, codes: list[str] | None = None) -> dict:
    """分钟线：仅东财源，近 5 个交易日。限流时立即停止，整轮标 failed。"""
    codes = codes or config.pool_codes()
    batch = store.new_batch_id()
    target = last_completed_trading_day(conn)
    run_id = writers.start_run(conn, "minute_bars", target, "eastmoney", batch)
    total, errors = 0, []
    cutoff = (date.today() - timedelta(days=config.MINUTE_BARS_RETAIN_DAYS)).isoformat()
    for code in codes:
        try:
            bars, src = market.minute_bars(code)
            market.throttle()
            checked = validate.check_bars(bars, "1m")
            with store.transaction(conn):
                writers.upsert_bars(conn, code, "1m", checked["ok"], src)
            total += len(checked["ok"])
        except market.RateLimited as e:
            errors.append(f"{code}: 限流 {e}")
            break
        except Exception as e:  # noqa: BLE001
            errors.append(f"{code}: {type(e).__name__} {e}")
    status = "ok" if not errors else ("partial" if total else "failed")
    with store.transaction(conn):
        writers.finish_run(conn, run_id, status, total, "；".join(errors)[:500] if errors else None)
    # 滚动清理
    with store.transaction(conn):
        conn.execute("DELETE FROM bar WHERE freq='1m' AND ts < ?", (cutoff,))
    return {"status": status, "rows": total, "errors": errors}


# ---------------- 快照 ----------------

def ingest_quotes(conn: sqlite3.Connection, codes: list[str] | None = None) -> dict:
    codes = codes or config.pool_codes()
    batch = store.new_batch_id()
    run_id = writers.start_run(conn, "quotes", date.today().isoformat(), "eastmoney", batch)
    try:
        quotes, src = market.spot_quotes(codes)
        with store.transaction(conn):
            writers.upsert_quotes(conn, quotes)
            writers.finish_run(conn, run_id, "ok" if quotes else "partial", len(quotes))
        return {"status": "ok", "rows": len(quotes)}
    except market.RateLimited as e:
        with store.transaction(conn):
            writers.finish_run(conn, run_id, "failed", 0, f"限流: {e}"[:500])
        return {"status": "failed", "rows": 0, "errors": [str(e)]}
    except Exception as e:  # noqa: BLE001
        with store.transaction(conn):
            writers.finish_run(conn, run_id, "failed", 0, f"{type(e).__name__}: {e}"[:500])
        return {"status": "failed", "rows": 0, "errors": [str(e)]}


# ---------------- 份额 ----------------

def ingest_shares(conn: sqlite3.Connection, target_date: str | None = None, codes: list[str] | None = None) -> dict:
    """按目标交易日拉份额。沪市可回溯；深市仅当日。"""
    codes = codes or config.pool_codes()
    target = target_date or last_completed_trading_day(conn)
    batch = store.new_batch_id()
    run_id = writers.start_run(conn, "shares", target, "sse/szse", batch)
    try:
        results, src, note = shares_adapter.fetch_shares_for(codes, target, lambda: is_trading_day(conn))
        raw_store.save_raw("shares", None, batch, [{"code": c, **r} for c, r in results], src)
        checked = validate.check_shares(results)
        n = 0
        with store.transaction(conn):
            for code, r in checked["ok"]:
                n += writers.upsert_shares(conn, code, [r], src, batch)
        missing = len(codes) - n
        status = "ok" if missing == 0 else ("partial" if n else "failed")
        parts = []
        if note:
            parts.append(note)
        if missing:
            parts.append(f"缺 {missing} 只")
        if checked["rejected"]:
            parts.append(f"拒绝 {len(checked['rejected'])}")
        with store.transaction(conn):
            writers.finish_run(conn, run_id, status, n, "；".join(parts) or None)
        return {"status": status, "rows": n, "missing": missing, "note": "；".join(parts)}
    except market.RateLimited as e:
        with store.transaction(conn):
            writers.finish_run(conn, run_id, "failed", 0, f"限流: {e}"[:500])
        return {"status": "failed", "rows": 0}
    except Exception as e:  # noqa: BLE001
        with store.transaction(conn):
            writers.finish_run(conn, run_id, "failed", 0, f"{type(e).__name__}: {e}"[:500])
        return {"status": "failed", "rows": 0}


def backfill_shares(conn: sqlite3.Connection, days: int = 120) -> dict:
    """回补沪市份额历史（深市不可回溯，跳过）。"""
    dates = recent_trading_days(conn, days)
    done, skipped = 0, 0
    for d in dates:
        r = ingest_shares(conn, target_date=d, codes=[c for c in config.pool_codes() if c.startswith("5")])
        if r["status"] in ("ok", "partial") and r["rows"]:
            done += 1
        else:
            skipped += 1
    return {"dates_done": done, "dates_skipped": skipped}


# ---------------- 净值 ----------------

def ingest_navs(conn: sqlite3.Connection, codes: list[str] | None = None, lookback_days: int = 400) -> dict:
    codes = codes or config.pool_codes()
    batch = store.new_batch_id()
    target = last_completed_trading_day(conn)
    run_id = writers.start_run(conn, "navs", target, "eastmoney", batch)
    since = (date.today() - timedelta(days=lookback_days)).isoformat()
    total, errors = 0, []
    for code in codes:
        try:
            rows = shares_adapter.nav_history(code)
            market.throttle()
            raw_store.save_raw("navs", code, batch, rows[-5:], "eastmoney")
            checked = validate.check_navs(rows)
            rows_in = [r for r in checked["ok"] if r["trade_date"] >= since]
            with store.transaction(conn):
                total += writers.upsert_navs(conn, code, rows_in, "eastmoney", batch)
        except market.RateLimited as e:
            errors.append(f"{code}: 限流")
            break
        except Exception as e:  # noqa: BLE001
            errors.append(f"{code}: {type(e).__name__}")
    status = "ok" if not errors else ("partial" if total else "failed")
    with store.transaction(conn):
        writers.finish_run(conn, run_id, status, total, "；".join(errors)[:500] if errors else None)
    return {"status": status, "rows": total, "errors": errors}


# ---------------- 重算 ----------------

def recompute(conn: sqlite3.Connection) -> dict:
    result = recompute_flow(conn)
    batch = store.new_batch_id()
    run_id = writers.start_run(conn, "recompute_flow", last_completed_trading_day(conn), "derived", batch)
    with store.transaction(conn):
        writers.finish_run(conn, run_id, "ok", sum(result.values()))
    return result

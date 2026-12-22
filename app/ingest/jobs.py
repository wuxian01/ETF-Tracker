"""采集任务：每个任务对应一条 ingest_run，流程统一为
拉取 → 落原始 → 校验 → 事务 upsert → 记录状态。失败不用旧值覆盖，不补零。"""
from __future__ import annotations

import logging
from datetime import date, timedelta

from sqlalchemy import Connection

from .. import config, raw_store, store, writers
from ..adapters import market, shares as shares_adapter
from ..flows import recompute_flow
from ..calendar import is_trading_day, last_completed_trading_day, recent_trading_days
from . import validate

log = logging.getLogger(__name__)


def _fmt(d: date) -> str:
    """将日期格式化为采集接口所需的日期字符串。"""
    return d.strftime("%Y%m%d")


# ---------------- 基础数据 ----------------

def sync_instruments(conn: Connection) -> int:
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

def ingest_daily_bars(conn: Connection, codes: list[str] | None = None, lookback_days: int = 30) -> dict:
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

def ingest_minute_bars(conn: Connection, codes: list[str] | None = None) -> dict:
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
        conn.exec_driver_sql("DELETE FROM bar WHERE freq='1m' AND ts < %s", (cutoff,))
    return {"status": status, "rows": total, "errors": errors}


# ---------------- 快照 ----------------

def ingest_quotes(conn: Connection, codes: list[str] | None = None) -> dict:
    """保存快照及实际来源，按实际更新数登记批次。无效或迟到行情不计入更新数。"""
    codes = codes or config.pool_codes()
    batch = store.new_batch_id()
    run_id = writers.start_run(conn, "quotes", date.today().isoformat(), "eastmoney", batch)
    try:
        quotes, src = market.spot_quotes(codes)
        with store.transaction(conn):
            rows = writers.upsert_quotes(conn, [dict(q, source=src) for q in quotes], batch)
            status = "ok" if rows == len(codes) else "partial"
            writers.finish_run(conn, run_id, status, rows)
        return {"status": status, "rows": rows}
    except market.RateLimited as e:
        with store.transaction(conn):
            writers.finish_run(conn, run_id, "failed", 0, f"限流: {e}"[:500])
        return {"status": "failed", "rows": 0, "errors": [str(e)]}
    except Exception as e:  # noqa: BLE001
        with store.transaction(conn):
            writers.finish_run(conn, run_id, "failed", 0, f"{type(e).__name__}: {e}"[:500])
        return {"status": "failed", "rows": 0, "errors": [str(e)]}


# ---------------- 份额 ----------------

def ingest_shares(conn: Connection, target_date: str | None = None, codes: list[str] | None = None) -> dict:
    """按目标交易日拉份额。沪深均按目标交易日查询。"""
    codes = codes or config.pool_codes()
    target = target_date or last_completed_trading_day(conn)
    batch = store.new_batch_id()
    run_id = writers.start_run(conn, "shares", target, "sse/szse", batch)
    try:
        # 把数据库日历注入适配器，回调负责将接口日期串转换为日期。
        results, src, note = shares_adapter.fetch_shares_for(
            codes, target, lambda d: is_trading_day(conn, date.fromisoformat(d)))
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


def backfill_shares(conn: Connection, days: int = 120) -> dict:
    """回补沪深份额历史。沪市 sse(date)、深市深交所日频接口，均可按目标日回溯。"""
    dates = recent_trading_days(conn, days)
    done, skipped, total_rows = 0, 0, 0
    for d in dates:
        r = ingest_shares(conn, target_date=d)
        total_rows += r.get("rows", 0)
        if r["status"] in ("ok", "partial") and r["rows"]:
            done += 1
        else:
            skipped += 1
    return {"dates_done": done, "dates_skipped": skipped, "rows": total_rows}


# ---------------- 净值 ----------------

def ingest_navs(conn: Connection, codes: list[str] | None = None, lookback_days: int = 400) -> dict:
    """逐只校验并写入回看期内的单位净值，返回处理行数和错误列表，遇限流停止。"""
    codes = codes or config.pool_codes()
    batch = store.new_batch_id()
    target = last_completed_trading_day(conn)
    run_id = writers.start_run(conn, "navs", target, "eastmoney", batch)
    since = (date.today() - timedelta(days=lookback_days)).isoformat()
    start_ymd = since.replace("-", "")
    end_ymd = date.today().strftime("%Y%m%d")
    total, errors = 0, []
    for code in codes:
        try:
            rows = shares_adapter.nav_history(code, start_ymd, end_ymd)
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

def recompute(conn: Connection) -> dict:
    """重算持仓池净申赎并记录任务总行数，返回各基金的处理行数。"""
    result = recompute_flow(conn)
    batch = store.new_batch_id()
    run_id = writers.start_run(conn, "recompute_flow", last_completed_trading_day(conn), "derived", batch)
    with store.transaction(conn):
        writers.finish_run(conn, run_id, "ok", sum(result.values()))
    return result


# ---------------- 日更编排 ----------------

def _is_open(conn: Connection, d: str) -> bool:
    """目标日是否为交易日；日历缺覆盖时按工作日近似。"""
    return is_trading_day(conn, date.fromisoformat(d))


def daily_update(conn: Connection, force: bool = False) -> dict:
    """盘后一键更新：交易日门禁 → 日线 → 份额 → 净值(增量) → 净申赎重算。

    非交易日直接跳过，不产生子任务的 ingest_run；force=True 用于补跑历史日。
    每一步独立记录 ingest_run，失败不阻断后续步骤，最终返回聚合状态。
    """
    target = last_completed_trading_day(conn)
    if not force and not _is_open(conn, target):
        return {"target": target, "status": "skipped", "reason": "非交易日", "steps": {}}

    batch = store.new_batch_id()
    run_id = writers.start_run(conn, "daily_update", target, "orchestrator", batch)
    steps: dict[str, dict] = {}
    steps["daily_bars"] = ingest_daily_bars(conn)
    steps["shares"] = ingest_shares(conn)
    steps["navs"] = ingest_navs(conn, lookback_days=config.NAV_INCREMENT_DAYS)
    steps["flow"] = {"status": "ok", "rows": sum(recompute(conn).values())}

    failed = [k for k, v in steps.items() if v.get("status") == "failed"]
    partial = [k for k, v in steps.items() if v.get("status") == "partial"]
    status = "failed" if len(failed) == len(steps) else ("partial" if failed or partial else "ok")
    note = None
    if failed or partial:
        note = "异常步骤: " + ",".join(failed + partial)
    with store.transaction(conn):
        writers.finish_run(conn, run_id, status, None, note)
    return {"target": target, "status": status, "steps": steps}


def catchup(conn: Connection, days: int = 30) -> dict:
    """缺口补采：按交易日回看 days 天，重跑日线/份额/净值/申赎。

    日线按自然日回看（days 个交易日约需 days*1.5+7 个自然日），
    沪深份额与净值均支持按目标日区间回补。幂等 upsert，可反复执行。
    返回逐日份额补采结果。
    """
    dates = recent_trading_days(conn, days)
    daily = ingest_daily_bars(conn, lookback_days=int(days * 1.5) + 7)
    share_by_day: dict[str, dict] = {}
    for d in dates:
        share_by_day[d] = ingest_shares(conn, target_date=d)
    navs = ingest_navs(conn, lookback_days=days)
    flow_rows = sum(recompute(conn).values())
    ok_days = [d for d, r in share_by_day.items() if r.get("status") in ("ok", "partial") and r.get("rows")]
    return {
        "days": len(dates), "daily": daily,
        "share_ok_days": len(ok_days), "share_detail": share_by_day,
        "navs": navs, "flow_rows": flow_rows,
    }

"""数据写入：事务化 upsert。所有函数在 transaction() 内调用。"""
from __future__ import annotations

import json

from sqlalchemy import Connection

from .store import now_iso, transaction


def upsert_instruments(conn: Connection, rows: list[dict]) -> int:
    """按代码写入基金资料并返回处理数，未提供上市日期时保留原值。"""
    n = 0
    for r in rows:
        conn.exec_driver_sql(
            """INSERT INTO instrument(code, name, asset_type, market, index_name, in_pool, holders, listed_date, updated_at)
               VALUES(%s,%s,'etf',%s,%s,%s,%s,%s,%s)
               ON CONFLICT(code) DO UPDATE SET
                 name=excluded.name, market=excluded.market, index_name=excluded.index_name,
                 in_pool=excluded.in_pool, holders=excluded.holders, listed_date=COALESCE(excluded.listed_date, instrument.listed_date),
                 updated_at=excluded.updated_at""",
            (r["code"], r["name"], r["market"], r.get("index_name"), int(r.get("in_pool", 0)),
             json.dumps(r.get("holders", []), ensure_ascii=False), r.get("listed_date"), now_iso()),
        )
        n += 1
    return n


def upsert_calendar(conn: Connection, market: str, dates: list[tuple[str, int]]) -> int:
    """按市场和日期更新开市标志，返回输入日历行数。"""
    if not dates:
        return 0
    conn.exec_driver_sql(
        "INSERT INTO trading_calendar(market, trade_date, is_open) VALUES(%s,%s,%s) "
        "ON CONFLICT(market, trade_date) DO UPDATE SET is_open=excluded.is_open",
        [(market, d, o) for d, o in dates],
    )
    return len(dates)


def upsert_bars(conn: Connection, code: str, freq: str, bars: list[dict], source: str, raw_hash: str | None = None) -> int:
    """写入指定频率的行情并返回处理数，成交量用手、成交额用元。
    同一键重跑时覆盖为新值（视为上游修订）。"""
    if not bars:
        return 0
    ts_now = now_iso()
    rows = [
        (code, freq, b["ts"], b.get("open"), b.get("high"), b.get("low"), b.get("close"),
         b.get("volume"), b.get("amount"), b.get("pct_chg"), "none", source, raw_hash, ts_now)
        for b in bars
    ]
    conn.exec_driver_sql(
        """INSERT INTO bar(code, freq, ts, open, high, low, close, volume, amount, pct_chg, adj, source, raw_hash, ingested_at)
           VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
           ON CONFLICT(code, freq, ts, adj) DO UPDATE SET
             open=excluded.open, high=excluded.high, low=excluded.low, close=excluded.close,
             volume=excluded.volume, amount=excluded.amount, pct_chg=excluded.pct_chg,
             source=excluded.source, raw_hash=excluded.raw_hash, ingested_at=excluded.ingested_at""",
        rows,
    )
    return len(rows)


def upsert_quotes(conn: Connection, quotes: list[dict]) -> int:
    """按代码更新最新行情快照，返回处理的报价数。"""
    ts_now = now_iso()
    for q in quotes:
        conn.exec_driver_sql(
            """INSERT INTO quote_latest(code, price, prev_close, pct, iopv, premium, volume, amount, quote_time, fetched_at, source, status)
               VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT(code) DO UPDATE SET
                 price=excluded.price, prev_close=excluded.prev_close, pct=excluded.pct, iopv=excluded.iopv,
                 premium=excluded.premium, volume=excluded.volume, amount=excluded.amount,
                 quote_time=excluded.quote_time, fetched_at=excluded.fetched_at, source=excluded.source, status=excluded.status""",
            (q["code"], q.get("price"), q.get("prev_close"), q.get("pct"), q.get("iopv"), q.get("premium"),
             q.get("volume"), q.get("amount"), q.get("quote_time"), ts_now, q.get("source", ""), q.get("status", "ok")),
        )
    return len(quotes)


def upsert_shares(conn: Connection, code: str, rows: list[dict], source: str, batch_id: str) -> int:
    """写入指定来源的每日份额（份），返回处理数。
    份额按 (code, trade_date, source) 幂等；同一来源重跑覆盖为修订。"""
    ts_now = now_iso()
    n = 0
    for r in rows:
        conn.exec_driver_sql(
            """INSERT INTO share_daily(code, trade_date, shares, source, batch_id, status, ingested_at)
               VALUES(%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT(code, trade_date, source) DO UPDATE SET
                 shares=excluded.shares, batch_id=excluded.batch_id, status=excluded.status, ingested_at=excluded.ingested_at""",
            (code, r["trade_date"], r["shares"], source, batch_id, r.get("status", "ok"), ts_now),
        )
        n += 1
    return n


def upsert_navs(conn: Connection, code: str, rows: list[dict], source: str, batch_id: str) -> int:
    """按代码、交易日和来源写入净值及批次信息，返回处理数。"""
    ts_now = now_iso()
    n = 0
    for r in rows:
        conn.exec_driver_sql(
            """INSERT INTO nav_daily(code, trade_date, nav, source, batch_id, status, ingested_at)
               VALUES(%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT(code, trade_date, source) DO UPDATE SET
                 nav=excluded.nav, batch_id=excluded.batch_id, status=excluded.status, ingested_at=excluded.ingested_at""",
            (code, r["trade_date"], r["nav"], source, batch_id, r.get("status", "ok"), ts_now),
        )
        n += 1
    return n


def start_run(conn: Connection, job: str, target_date: str, source: str, batch_id: str) -> int:
    """登记待完成任务并返回数据库生成的任务编号，同批次可包含多个任务。"""
    with transaction(conn):
        return conn.exec_driver_sql(
            "INSERT INTO ingest_run(job, target_date, source, status, batch_id, started_at) "
            "VALUES(%s,%s,%s,%s,%s,%s) RETURNING id",
            (job, target_date, source, "pending", batch_id, now_iso()),
        ).scalar_one()


def finish_run(conn: Connection, run_id: int, status: str, rows: int | None, note: str | None = None) -> None:
    """按任务编号更新最终状态、处理行数、备注及结束时间。"""
    conn.exec_driver_sql(
        "UPDATE ingest_run SET status=%s, rows=%s, note=%s, finished_at=%s WHERE id=%s",
        (status, rows, note, now_iso(), run_id),
    )


def record_raw(conn: Connection, batch_id: str, job: str, code: str | None, path: str, sha256: str, rows: int | None) -> None:
    """按批次、任务和可空代码登记原始文件路径、校验值与行数。"""
    conn.exec_driver_sql(
        "INSERT INTO raw_file(batch_id, job, code, path, sha256, rows, created_at) VALUES(%s,%s,%s,%s,%s,%s,%s) "
        "ON CONFLICT(batch_id, job, code) DO UPDATE SET path=excluded.path, sha256=excluded.sha256, "
        "rows=excluded.rows, created_at=excluded.created_at",
        (batch_id, job, code, path, sha256, rows, now_iso()),
    )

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


def upsert_quotes(conn: Connection, quotes: list[dict], batch_id=None) -> int:
    """在调用者事务内写快照。v2 按代码顺序加锁避免交叉等待，返回实际更新数。

    批次内的原始行号在排序前确定，保证拒绝行也能定位。旧库保留原写入格式。
    """
    from . import config, store

    if config.FLOW_METHOD_VERSION == "v2":
        batch = batch_id or store.new_batch_id()
        ordered = sorted(enumerate(quotes), key=lambda item: item[1]["code"])
        return sum(verified_quote(conn, q, batch, str(i)) for i, q in ordered)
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


def verified_quote(conn, quote, batch, locator):
    """持有事务时按源时点更新一只快照，返回实际变动行数。原件及拒绝原因同时入库。

    例如 10:06 抓到的 10:00 行情不能替换已入库的 10:05 行情。两次源时间
    相同且价格不同则记录争议，不用到达顺序解决争议。缺日期不能由本机补齐。
    """
    from datetime import datetime
    from decimal import Decimal
    from . import quality, store

    code = quote["code"]
    fields = ("price", "prev_close", "pct", "iopv", "premium", "volume", "amount")
    values = [Decimal(str(quote[k])) if quote.get(k) is not None else None for k in fields]
    instant = quality.source_time(quote.get("quote_time"))
    fetched = datetime.now(store.SHANGHAI)
    reason = None

    # 首笔写入时快照行还不存在，先锁定标的，后来的事务才能读到完整的比较基准。
    conn.exec_driver_sql("SELECT code FROM instrument WHERE code=%s FOR UPDATE", (code,)).one()
    old = conn.exec_driver_sql("SELECT * FROM quote_latest WHERE code=%s FOR UPDATE", (code,)).first()
    prior = (old.observed_at or quality.source_time(old.quote_time)) if old else None
    if not instant or instant > fetched:
        reason = "行情时点无效"
    elif not all(v is None or v.is_finite() for v in values) or not values[0] or values[0] < 0:
        reason = "行情数值无效"
    elif prior and instant < prior:
        reason = "行情迟到"
    elif prior and instant == prior and values != [getattr(old, k) for k in fields]:
        reason = "等时行情冲突"

    quality.save(conn, code, "quote", instant.replace(tzinfo=None) if instant else None,
                 "spot", batch, locator, quote, "元", value=None if reason else values[0],
                 fetched=fetched, reason=reason)
    if reason or instant == prior:
        return 0
    # 写入时再比较一次，防止较早的快照覆盖其他写入路径提交的较新时点。
    return conn.exec_driver_sql("""INSERT INTO quote_latest
        (code,price,prev_close,pct,iopv,premium,volume,amount,quote_time,fetched_at,source,status,observed_at)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        ON CONFLICT(code) DO UPDATE SET
          price=excluded.price,prev_close=excluded.prev_close,pct=excluded.pct,
          iopv=excluded.iopv,premium=excluded.premium,volume=excluded.volume,amount=excluded.amount,
          quote_time=excluded.quote_time,fetched_at=excluded.fetched_at,source=excluded.source,
          status=excluded.status,observed_at=excluded.observed_at
        WHERE quote_latest.observed_at IS NULL OR quote_latest.observed_at<excluded.observed_at""",
        (code, *values, instant.replace(tzinfo=None).isoformat(sep=" "), fetched,
         quote.get("source", "eastmoney"), quote.get("status", "ok"), instant)).rowcount

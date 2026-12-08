"""SQLite 存储层：连接、schema、幂等 upsert 与查询。

设计要点（对应技术方案第 04 节）：
- WAL 模式 + 短事务；采集进程串行写入
- 所有 upsert 以唯一键幂等，同日重跑不产生重复
- 缺失不以零填充；修订保留 raw 版本
- 金额/份额入库以「份」和「元」为基准，页面按亿展示
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Iterator

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS instrument (
    code        TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    asset_type  TEXT NOT NULL DEFAULT 'etf',   -- etf | index
    market      TEXT NOT NULL,                  -- SH | SZ
    index_name  TEXT,
    in_pool     INTEGER NOT NULL DEFAULT 0,
    holders     TEXT,                          -- JSON 数组，披露该 ETF 的主体
    listed_date TEXT,
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS watchlist (
    code       TEXT PRIMARY KEY REFERENCES instrument(code),
    group_name TEXT NOT NULL DEFAULT 'default',
    sort_order INTEGER NOT NULL DEFAULT 0,
    added_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS trading_calendar (
    market    TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    is_open   INTEGER NOT NULL,
    PRIMARY KEY (market, trade_date)
);

CREATE TABLE IF NOT EXISTS benchmark_link (
    code         TEXT NOT NULL REFERENCES instrument(code),
    index_name   TEXT NOT NULL,
    effective_from TEXT NOT NULL,
    effective_to   TEXT,
    source       TEXT,
    PRIMARY KEY (code, index_name, effective_from)
);

CREATE TABLE IF NOT EXISTS bar (
    code      TEXT NOT NULL REFERENCES instrument(code),
    freq      TEXT NOT NULL,                 -- 1d | 1m
    ts        TEXT NOT NULL,                 -- 日线: 交易日; 分钟: 'YYYY-MM-DD HH:MM'
    open      REAL, high REAL, low REAL, close REAL,
    volume    REAL,                          -- 手
    amount    REAL,                          -- 元
    pct_chg   REAL,
    adj       TEXT NOT NULL DEFAULT 'none',  -- 复权口径
    source    TEXT NOT NULL,
    raw_hash  TEXT,
    ingested_at TEXT NOT NULL,
    PRIMARY KEY (code, freq, ts, adj)
);
CREATE INDEX IF NOT EXISTS idx_bar_code_freq_ts ON bar(code, freq, ts);

CREATE TABLE IF NOT EXISTS quote_latest (
    code        TEXT PRIMARY KEY REFERENCES instrument(code),
    price       REAL,
    prev_close  REAL,
    pct         REAL,
    iopv        REAL,
    premium     REAL,
    volume      REAL,
    amount      REAL,
    quote_time  TEXT,
    fetched_at  TEXT NOT NULL,
    source      TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'ok'
);

CREATE TABLE IF NOT EXISTS share_daily (
    code       TEXT NOT NULL REFERENCES instrument(code),
    trade_date TEXT NOT NULL,
    shares     REAL,                         -- 份
    source     TEXT NOT NULL,
    batch_id   TEXT,
    status     TEXT NOT NULL DEFAULT 'ok',   -- ok | revised | partial
    ingested_at TEXT NOT NULL,
    PRIMARY KEY (code, trade_date, source)
);

CREATE TABLE IF NOT EXISTS nav_daily (
    code       TEXT NOT NULL REFERENCES instrument(code),
    trade_date TEXT NOT NULL,
    nav        REAL,                         -- 元/份
    source     TEXT NOT NULL,
    batch_id   TEXT,
    status     TEXT NOT NULL DEFAULT 'ok',
    ingested_at TEXT NOT NULL,
    PRIMARY KEY (code, trade_date, source)
);

CREATE TABLE IF NOT EXISTS flow_daily (
    code       TEXT NOT NULL REFERENCES instrument(code),
    trade_date TEXT NOT NULL,
    flow       REAL,                         -- 元；净申购为正
    cover      INTEGER NOT NULL DEFAULT 0,   -- 1 = 当日有效
    method     TEXT NOT NULL,
    computed_at TEXT NOT NULL,
    PRIMARY KEY (code, trade_date, method)
);

CREATE TABLE IF NOT EXISTS ingest_run (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    job         TEXT NOT NULL,
    target_date TEXT NOT NULL,
    source      TEXT NOT NULL,
    status      TEXT NOT NULL,               -- ok | partial | pending | failed
    rows        INTEGER,
    note        TEXT,
    batch_id    TEXT NOT NULL,
    started_at  TEXT NOT NULL,
    finished_at TEXT
);

CREATE TABLE IF NOT EXISTS raw_file (
    batch_id   TEXT NOT NULL,
    job        TEXT NOT NULL,
    code       TEXT,
    path       TEXT NOT NULL,
    sha256     TEXT NOT NULL,
    rows       INTEGER,
    created_at TEXT NOT NULL,
    PRIMARY KEY (batch_id, job, code)
);
"""


def connect(db_path: Path | str | None = None) -> sqlite3.Connection:
    db_path = Path(db_path) if db_path else config.DB_PATH
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    return conn


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """短事务：BEGIN IMMEDIATE 避免写锁升级冲突。"""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except Exception:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def new_batch_id() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3]

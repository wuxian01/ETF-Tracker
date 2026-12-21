"""PostgreSQL 连接池与事务。建表只通过 Alembic 执行。"""
from __future__ import annotations

import os
from contextlib import contextmanager
from datetime import datetime
from functools import lru_cache
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import Connection, Engine, create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

SHANGHAI = ZoneInfo("Asia/Shanghai")


def build_engine(url: str, *, options: str = "") -> Engine:
    try:
        parsed = make_url(url)
    except (ArgumentError, ValueError):
        raise RuntimeError("请设置有效的 PostgreSQL DATABASE_URL") from None
    if parsed.drivername not in ("postgresql", "postgresql+psycopg") or not parsed.database:
        raise RuntimeError("DATABASE_URL 必须指定 PostgreSQL 数据库")
    return create_engine(
        parsed.set(drivername="postgresql+psycopg"),
        pool_pre_ping=True, pool_size=5, max_overflow=5, hide_parameters=True,
        connect_args={"options": f"-c timezone=Asia/Shanghai -c datestyle=ISO,YMD {options}", "connect_timeout": 8},
    )


@lru_cache(maxsize=1)
def get_engine() -> Engine:
    return build_engine(os.environ.get("DATABASE_URL", ""))


def connect() -> Connection:
    return get_engine().connect()


def transaction(conn: Connection):
    """已有外层事务时使用保存点，避免提前提交调用方的写入。"""
    return conn.begin_nested() if conn.in_transaction() else conn.begin()


def query(conn: Connection, sql: str, params: tuple = ()):
    """读操作返回已缓冲的映射结果，避免跨网络采集持有空闲事务。"""
    if conn.in_transaction():
        return conn.exec_driver_sql(sql, params).mappings()
    with conn.begin():
        return conn.exec_driver_sql(sql, params).mappings()


@contextmanager
def collection_lock(conn: Connection):
    """会话级互斥跨越多个短事务。归还连接池前必须解锁。"""
    key = 0x45544602
    with conn.begin():
        acquired = conn.exec_driver_sql("SELECT pg_try_advisory_lock(%s)", (key,)).scalar_one()
    try:
        yield acquired
    finally:
        if acquired and not conn.invalidated:
            try:
                conn.rollback()
                with conn.begin():
                    conn.exec_driver_sql("SELECT pg_advisory_unlock(%s)", (key,))
            except Exception:
                conn.invalidate()
                raise


def now_iso() -> str:
    return datetime.now(SHANGHAI).isoformat(timespec="microseconds")


def new_batch_id() -> str:
    return datetime.now(SHANGHAI).strftime("%Y%m%d-%H%M%S-") + uuid4().hex

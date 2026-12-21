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
    """检查 PostgreSQL 地址并创建使用上海时区的连接池，配置不合法时抛出异常。"""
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
    """从环境变量创建并缓存进程内共享的数据库引擎。"""
    return build_engine(os.environ.get("DATABASE_URL", ""))


def connect() -> Connection:
    """从共享连接池获取连接，由调用方负责关闭或归还。"""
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
    # 所有采集进程和历史导入共用同一个锁号，避免同库写任务互相穿插。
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
    """返回带上海时区偏移和微秒精度的当前时间字符串。"""
    return datetime.now(SHANGHAI).isoformat(timespec="microseconds")


def new_batch_id() -> str:
    """组合上海时间与随机后缀，生成用于关联任务和原始文件的批次号。"""
    return datetime.now(SHANGHAI).strftime("%Y%m%d-%H%M%S-") + uuid4().hex

"""真实 PostgreSQL 测试。每个用例单独使用随机 schema，不读取业务连接。"""
import os
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import make_url
from sqlalchemy.schema import CreateSchema, DropSchema

from app import config, store


def migrate(engine, revision="head"):
    """使用测试连接升级到指定版本或回退至空结构。"""
    cfg = Config("alembic.ini")
    with engine.connect() as conn:
        cfg.attributes["connection"] = conn
        if revision == "base":
            command.downgrade(cfg, revision)
        else:
            command.upgrade(cfg, revision)


@pytest.fixture
def pg_engine(monkeypatch, tmp_path):
    """在独立测试库创建随机模式并注入引擎，测试结束后仅删除本次模式。"""
    url = os.environ.get("TEST_DATABASE_URL")
    if not url or not (make_url(url).database or "").endswith("_test"):
        pytest.fail("请提供独立的 TEST_DATABASE_URL，数据库名必须以 _test 结尾")
    schema = "case_" + uuid4().hex
    engine = store.build_engine(url, options=f"-c search_path={schema}")
    with engine.begin() as conn:
        assert conn.exec_driver_sql("SELECT current_database()").scalar_one().endswith("_test")
        conn.execute(CreateSchema(schema))
        assert conn.exec_driver_sql("SELECT current_schema()").scalar_one() == schema
    # 让应用也复用当前隔离引擎，避免测试意外连接运行库。
    monkeypatch.setattr(store, "get_engine", lambda: engine)
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "RAW_DIR", tmp_path / "raw")
    try:
        migrate(engine)
        yield engine
    finally:
        with engine.begin() as conn:
            conn.execute(DropSchema(schema, cascade=True))
        engine.dispose()

import json
import sqlite3
from contextlib import closing
from copy import deepcopy

import pytest

from app.history import importer
from app.history.audit import reconcile
from app.history.importer import sequence
from app.history.records import classify, read_source, read_target
from app.history.runner import endpoint, identity, load_plan, make_plan
from app.history.snapshot import FIELDS, Blocked, backup, checked, inspect_backup, save


@pytest.fixture
def source(tmp_path):
    """创建仅含旧版业务字段的临时 SQLite 文件并返回路径。"""
    path = tmp_path / "old.db"
    with closing(sqlite3.connect(path)) as db:
        for t, cols in FIELDS.items():
            db.execute(f"create table {t} ({','.join(cols)})")
    return path


def test_snapshot_wal(source, tmp_path):
    """验证在线快照只收录已提交事务，空表范围留空且重复备份不会覆盖。"""
    folder = tmp_path / "run"
    with closing(sqlite3.connect(source)) as db:
        db.execute("pragma journal_mode=wal")
        db.execute("insert into trading_calendar values ('SH','2026-01-01',0)")
        db.commit()
        db.execute("insert into trading_calendar values ('SZ','2026-01-02',1)")
        result = backup(source, folder)
        assert result["tables"]["bar"] == dict(count=0, first=None, last=None)
        assert result["tables"]["trading_calendar"] == dict(count=1, first="2026-01-01", last="2026-01-01")
        assert db.execute("select count(*) from trading_calendar").fetchone()[0] == 2
    assert inspect_backup(checked(folder)[0]) == result
    with pytest.raises(FileExistsError):
        backup(source, folder)


@pytest.mark.parametrize("change", ["drop table bar", "pragma user_version=1",
                                   "alter table bar add column surprise", "replace", "corrupt"])
def test_invalid_backup(source, tmp_path, change):
    """验证版本、结构、内容或完整性异常均会阻止试算并返回失败状态。"""
    folder = tmp_path / "run"
    backup(source, folder)
    path = folder / "history.sqlite"
    path.chmod(0o600)
    if change == "corrupt":
        path.write_bytes(b"broken" * 100)
    else:
        with closing(sqlite3.connect(path)) as db:
            db.execute("insert into trading_calendar values ('SH','2026-01-01',1)"
                       if change == "replace" else change)
            db.commit()
    with pytest.raises((Blocked, sqlite3.DatabaseError)):
        checked(folder)
    from app.history.__main__ import main
    assert main(["--run", str(folder)]) == 1
    assert not (folder / "plan.json").exists()


T = "2026-01-02 00:00:00"


def insert(db, table, *values):
    """按测试表声明的字段顺序插入一行样本，提交由调用方负责。"""
    db.execute(f"insert into {table} values ({','.join(['?'] * len(values))})", values)


def populate(path):
    """写入覆盖全部业务表的样本，包含同批多任务、多来源、空值与零值。"""
    with closing(sqlite3.connect(path)) as db:
        insert(db, "instrument", "A", "ETF", "etf", "SH", None, 1, "[]", None, T)
        insert(db, "trading_calendar", "SH", "2026-01-02", 1)
        insert(db, "trading_calendar", "SH", "2026-01-05", 1)
        for i in [50, 51]:
            insert(db, "ingest_run", i, "daily", "2026-01-02", "s", "ok", 1, None, "batch", T, None)
        insert(db, "watchlist", "A", "default", 1, T)
        insert(db, "benchmark_link", "A", "idx", "2026-01-01", None, "s")
        insert(db, "bar", "A", "1d", "2026-01-02", 1, 1, 1, 1, 123.45, 12345, None, "none", "s", None, T)
        insert(db, "quote_latest", "A", 1, 1, 0, None, None, 0, 0, None, "2026-01-01T16:00:00Z", "s", "ok")
        for s in ["s", "s2"]:
            insert(db, "share_daily", "A", "2026-01-02", 100, s, "batch", "ok", T)
        insert(db, "nav_daily", "A", "2026-01-02", "1.000000123456789", "s", "batch", "ok", T)
        insert(db, "raw_file", "batch", "daily", None, "data/file", "a" * 64, 1, T)
        insert(db, "flow_daily", "A", "2026-01-02", None, 0, "v1", T)
        insert(db, "flow_daily", "A", "2026-01-05", 0, 1, "v1", T)
        db.commit()


def test_guard(monkeypatch, pg_engine):
    """验证缺失地址、库名伪装及与实际连接不符的目标均被拒绝。"""
    monkeypatch.delenv("CANDIDATE_URL", raising=False)
    with pytest.raises(Blocked):
        endpoint("candidate")
    for name in ["etf", "etf_v021_restore", "etf_v021_candidate?dbname=etf"]:
        monkeypatch.setenv("CANDIDATE_URL", f"postgresql://localhost/{name}")
        with pytest.raises(Blocked):
            endpoint("candidate")
    with pg_engine.connect() as conn, pytest.raises(Blocked):
        identity(conn, "etf_v021_candidate")


def test_wrong_revision():
    """模拟目标结构版本错误，验证迁移前即阻断。"""
    from unittest.mock import Mock
    conn = Mock()
    conn.exec_driver_sql.return_value.one.return_value = ("candidate", 1, "public", "170012")
    conn.exec_driver_sql.return_value.scalars.return_value.all.return_value = ["wrong"]
    with pytest.raises(Blocked, match="Alembic"):
        identity(conn, "candidate")


def test_plan(source, tmp_path, pg_engine):
    """验证试算保留目标独有日历和时间戳，拒绝失效报告及同键冲突。"""
    populate(source)
    with pg_engine.begin() as conn:
        conn.exec_driver_sql("insert into trading_calendar values ('SH','2026-01-01',0),('SH','2026-01-02',1)")
        conn.exec_driver_sql("insert into instrument values ('A','ETF','etf','SH',NULL,1,'[]',NULL,now())")
        base = read_target(conn)
        rows, issues = read_source(source)
        p = make_plan(rows, issues, "hash", {}, base, sequence(conn))
        assert p["passed"] and len(p["retained_instrument_times"]) == 1
        assert p["counts"]["trading_calendar"] == dict(new=1, same=1, target_only=1, conflicts=0, rejected=0)
        assert read_target(conn) == base
        out = tmp_path / "plan"
        save(out, p)
        assert load_plan(out, rows, issues, "hash") == p
        for path, sha in [(None, "hash"), (out, "modified")]:
            with pytest.raises(Blocked):
                load_plan(path, rows, issues, sha)
        base["trading_calendar"]['["SH","2026-01-02"]']["is_open"] = 0
        save(out, make_plan(rows, issues, "hash", {}, base, sequence(conn)))
        assert json.loads(out.read_text())["conflicts"][0]["fields"] == ["is_open"]
        with pytest.raises(Blocked):
            load_plan(out, rows, issues, "hash")


@pytest.mark.parametrize("sql,field", [
    ("update bar set ts='bad'", "ts"), ("update bar set source=null", "source"),
    ("update nav_daily set batch_id='ghost'", "batch_id"), ("update bar set volume='nan'", "volume"),
    ("insert into bar select * from bar", "code freq ts adj")])
def test_rejected(source, sql, field):
    """验证非法值、断开引用与重复键均能定位到字段且无法通过试算。"""
    populate(source)
    with closing(sqlite3.connect(source)) as db:
        db.execute(sql)
        db.commit()
    rows, issues = read_source(source)
    assert issues[0]["field"] == field and issues[0]["key"]
    assert not classify(rows, rows, issues)["passed"]


def setup_plan(conn, source):
    """建立样本和已通过的试算基线，结束读事务后返回源记录与报告。"""
    populate(source)
    rows, issues = read_source(source)
    plan = make_plan(rows, issues, "hash", {}, read_target(conn), sequence(conn))
    assert not issues and plan["passed"]
    conn.commit()
    return rows, plan


def test_baseline_drift(pg_engine, source, tmp_path):
    """验证试算后新增的目标行会阻止导入，且不会留下进度文件。"""
    with pg_engine.connect() as conn:
        rows, plan = setup_plan(conn, source)
        conn.exec_driver_sql("insert into trading_calendar values ('SZ','2026-01-01',0)")
        conn.commit()
        with pytest.raises(Blocked, match="变化"):
            importer.execute(conn, {}, plan, rows, tmp_path)
        assert not read_target(conn)["instrument"]
        assert not (tmp_path / "progress.json").exists()


def test_roundtrip(pg_engine, source, tmp_path):
    """核对完整导入后的各表字段、单位、时区和精度，确保重跑不增行且新编号可用。"""
    with pg_engine.connect() as conn:
        rows, plan = setup_plan(conn, source)
        first = importer.execute(conn, {}, plan, rows, tmp_path)
        assert first["inserted"] == sum(map(len, rows.values()))
        again = importer.execute(conn, {}, plan, rows, tmp_path, resume=True)
        assert again["inserted"] == 0
        actual = read_target(conn)
        assert all(actual.values()) and actual == rows
        assert next(iter(actual["bar"].values()))["volume"] == "123.45"
        assert next(iter(actual["quote_latest"].values()))["fetched_at"] == "2026-01-02T00:00:00+08:00"
        assert next(iter(actual["nav_daily"].values()))["nav"] == "1.000000123456789"
        assert conn.exec_driver_sql("select nextval('ingest_run_id_seq')").scalar_one() == 52


@pytest.mark.parametrize("after_commit", [False, True])
def test_crash(pg_engine, source, tmp_path, monkeypatch, after_commit):
    """在批内或提交后进度落盘前注入故障，验证续跑结果与完整样本相同。"""
    with pg_engine.connect() as conn:
        rows, plan = setup_plan(conn, source)

        def fail_insert(c, t, records):
            """写入批次首行后模拟日历批次中断，触发事务回滚。"""
            original(c, t, records[:1])
            if t == "trading_calendar":
                raise RuntimeError("crash")

        def fail_progress(path, state):
            """模拟第二批提交后进度写入失败，其他批次正常保存。"""
            if state["completed"] == 2:
                raise RuntimeError("crash")
            save(path, state)

        original = importer.insert_batch
        with monkeypatch.context() as m:
            if after_commit:
                m.setattr(importer, "save", fail_progress)
            else:
                m.setattr(importer, "insert_batch", fail_insert)
            with pytest.raises(RuntimeError, match="crash"):
                importer.execute(conn, {}, plan, rows, tmp_path)
        assert len(read_target(conn)["trading_calendar"]) == (2 if after_commit else 0)
        conn.commit()
        importer.execute(conn, {}, plan, rows, tmp_path, resume=True)
        assert read_target(conn) == rows


def test_lock_and_sequence(pg_engine, source, tmp_path):
    """验证并发导入被拒绝，已领先的任务序列不回拨。"""
    with pg_engine.connect() as conn, pg_engine.connect() as other:
        conn.exec_driver_sql("select setval('ingest_run_id_seq',100,true)")
        rows, plan = setup_plan(conn, source)
        with importer.collection_lock(other) as acquired:
            assert acquired
            with pytest.raises(Blocked, match="同库"):
                importer.execute(conn, {}, plan, rows, tmp_path)
        assert importer.execute(conn, {}, plan, rows, tmp_path)["sequence"] == [100, True]
        assert conn.exec_driver_sql("select nextval('ingest_run_id_seq')").scalar_one() == 101


def test_empty_sequence(pg_engine, source, tmp_path):
    """验证空库导入不会消耗第一个任务编号。"""
    with pg_engine.connect() as conn:
        rows, issues = read_source(source)
        plan = make_plan(rows, issues, "hash", {}, read_target(conn), sequence(conn))
        conn.commit()
        assert importer.execute(conn, {}, plan, rows, tmp_path)["sequence"] == [1, False]


def test_diff_keys(source):
    """验证即使行数相同也能识别键的新增和缺失。"""
    populate(source)
    data, _ = read_source(source)
    actual = deepcopy(data)
    rows = actual["instrument"]
    rows["new"] = rows.pop(next(iter(rows)))
    out = reconcile(data, actual, {"trading_calendar": ["extra"]})
    assert {d["reason"] for d in out["differences"]} == {"缺失", "额外"}
    assert not out["summary"]["passed"]
    assert out["target_only"]["trading_calendar"] == ["extra"]


def test_metrics(source):
    """验证汇总相抵仍能发现单笔差异，区分零值、空值与一分钱边界。"""
    populate(source)
    data, _ = read_source(source)
    data["flow_daily"]["second"] = dict(list(data["flow_daily"].values())[1], code="B")
    out = reconcile(data, data, {})
    assert out["summary"]["multi_source"] == 1 and out["summary"]["passed"]
    assert out["metrics"]['day:["v1","2026-01-02"]']["flow"] is None
    assert out["metrics"]['window:["v1","A",5]'] == dict(days=1, flow="0")
    actual = deepcopy(data)
    blank, a, b = actual["flow_daily"].values()
    blank["flow"] = "0"
    a["flow"], b["flow"] = "0.02", "-0.02"
    next(iter(actual["share_daily"].values()))["shares"] = "101"
    next(iter(actual["bar"].values()))["amount"] = "12345.01"
    out = reconcile(data, actual, {})
    assert out["summary"]["source_disagreements"] == 1
    diffs = out["differences"]
    assert sum(d.get("over_cent", False) for d in diffs if d["table"] == "flow_daily") == 2
    assert any(d.get("field") == "flow" and d["expected"] is None for d in diffs)
    assert any(d.get("over_cent") is False for d in diffs)
    assert not any(d["key"].startswith("day:") for d in diffs)
    assert not out["summary"]["passed"]


def test_cutover_barriers(source, tmp_path, pg_engine, monkeypatch):
    """模拟恢复失败和两类源库增量，验证阻断切换并保留原始基线。"""
    from contextlib import contextmanager
    from types import SimpleNamespace
    from app.history import runner
    with pg_engine.connect() as conn:
        rows, plan = setup_plan(conn, source)
        args = SimpleNamespace(source=source, run=tmp_path, action="restore-check")

        @contextmanager
        def local_db(role):
            """将各数据库角色指向当前隔离连接，避免触及实际运行库。"""
            yield conn, {}

        monkeypatch.setattr(runner, "connect", local_db)
        assert runner.check_live(args, plan, rows)["live_unchanged"]
        with pytest.raises(Blocked, match="对账失败"):
            runner.dispatch(args, plan, rows)
        assert not json.loads((tmp_path / "restore-check.json").read_text())["summary"]["passed"]
        with closing(sqlite3.connect(source)) as old:
            insert(old, "trading_calendar", "SZ", "2026-01-01", 0)
            old.commit()
        with pytest.raises(Blocked, match="增量"):
            runner.check_live(args, plan, rows)
        conn.commit()
        with conn.begin():
            conn.exec_driver_sql("insert into trading_calendar values ('SZ','2026-01-01',0)")
            with pytest.raises(Blocked, match="增量"):
                runner.check_live(args, plan, rows)
            drift = json.loads((tmp_path / "live.json").read_text())
            assert drift["differences"][0]["reason"] == "额外"
            assert drift["differences"][0]["actual"]["market"] == "SZ"
            assert not plan["baseline"]["trading_calendar"]
        assert conn.exec_driver_sql("select 1").scalar_one() == 1

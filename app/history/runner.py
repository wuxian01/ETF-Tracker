"""连接只允许当前 Compose 的运行库及显式命名的隔离库。"""
import json
import os
import re
from contextlib import contextmanager

from sqlalchemy import make_url

from app.store import build_engine
from .audit import reconcile
from .importer import execute, expected, final_sequence, sequence
from .records import classify, read_source, read_target
from .snapshot import Blocked, digest, save

MAPPING = "0001_pg/v1"


def endpoint(role):
    """读取指定角色的连接地址并限制库名，返回地址与预期库名，禁止隐式回落。"""
    var = {"live": "DATABASE_URL", "candidate": "CANDIDATE_URL", "restore": "RESTORE_URL"}[role]
    url = os.getenv(var)
    if not url:
        raise Blocked(f"未提供 {var}")
    parsed = make_url(url)
    expected = "etf" if role == "live" else rf"etf_v021_{role}(_[0-9]+)?"
    if parsed.query or not re.fullmatch(expected, parsed.database or ""):
        raise Blocked(f"{var} 库名不符合隔离规则或包含额外参数")
    return url, parsed.database


def identity(conn, expected):
    """核实实际连接的库名、模式和版本，返回绑定试算报告的数据库身份。"""
    row = conn.exec_driver_sql(
        "select current_database(),oid,current_schema(),current_setting('server_version_num') "
        "from pg_database where datname=current_database()").one()
    if row[0] != expected or row[2] != "public" or int(row[3]) // 10000 != 17:
        raise Blocked("实际数据库、schema 或 PostgreSQL 版本不符合预期")
    if conn.exec_driver_sql("select version_num from alembic_version").scalars().all() != ["0001_pg"]:
        raise Blocked("Alembic 版本不兼容")
    return dict(name=row[0], oid=row[1], schema=row[2])


@contextmanager
def connect(role, *, write=False):
    """提供已验证的连接和库身份，默认使用只读快照，仅允许候选库显式开启写事务。"""
    if write and role != "candidate":
        raise Blocked("仅候选库允许写入")
    if write:
        endpoint("live")
    url, name = endpoint(role)
    engine = build_engine(url, options="-c search_path=public -c default_transaction_read_only=on")
    try:
        with engine.connect() as conn:
            with conn.begin():
                conn.exec_driver_sql("set transaction isolation level repeatable read, read only")
                db = identity(conn, name)
                if not write:
                    yield conn, db
                    return
            yield conn, db
    finally:
        engine.dispose()


def make_plan(source, issues, sha, db, base, seq):
    """绑定快照、映射版本和候选库基线，生成可复验的逐表试算报告。"""
    return dict(mapping=MAPPING, snapshot=sha, database=db, sequence=seq,
                baseline=base, baseline_hash=digest(base), source_hash=digest(source),
                **classify(source, base, issues))


def load_plan(path, source, issues, sha):
    """根据当前源数据重新计算报告，缺失、失败或内容变化时阻止执行。"""
    if not path or not path.is_file():
        raise Blocked("请用 --report 指定已通过的试算报告")
    p = json.loads(path.read_text())
    expected = make_plan(source, issues, sha, p["database"], p["baseline"], p["sequence"])
    if p != expected or not p["passed"]:
        raise Blocked("试算未通过或输入变化，请核查报告")
    return p


def run(args, path, sha):
    """读取源记录，生成只读试算报告或核验已有报告后分派迁移操作。"""
    source, issues = read_source(path)
    if args.action == "plan":
        output = args.run / "plan.json"
        if output.exists():
            raise Blocked("试算报告已存在，请保留原基线并使用新目录")
        with connect("live") as (conn, _):
            live_hash, seq = digest(read_target(conn)), sequence(conn)
        with connect("candidate") as (conn, db):
            plan = make_plan(source, issues, sha, db, read_target(conn), sequence(conn))
        # 即使表内容相同，自增序列也可能因已回滚的插入而变化。
        if (plan["baseline_hash"], plan["sequence"]) != (live_hash, seq):
            raise Blocked("候选库与运行库基线不一致，请重新建立快照")
        save(output, plan)
        if not plan["passed"]:
            raise Blocked("存在冲突或拒绝行，详见 plan.json")
        return dict(counts=plan["counts"], baseline=live_hash, passed=True)
    plan = load_plan(args.report, source, issues, sha)
    return dispatch(args, plan, source)


def dispatch(args, plan, source):
    """选择执行、续跑、对账或增量检查，复验失败时保留诊断报告并阻断。"""
    if args.action == "check-live":
        return check_live(args, plan, source)
    if args.action in ("execute", "resume"):
        with connect("candidate", write=True) as (conn, db):
            return execute(conn, db, plan, source, args.run, resume=args.action == "resume")
    if args.action in ("verify", "restore-check"):
        role = "candidate" if args.action == "verify" else "restore"
        with connect(role) as (conn, db):
            if role == "candidate" and db != plan["database"]:
                raise Blocked("候选库身份变更")
            wanted = expected(source, plan)
            report = reconcile(wanted, read_target(conn), plan["target_only"])
            summary = report["summary"]
            summary.update(database=db, sequence=sequence(conn), plan=digest(plan))
            if summary["sequence"] != final_sequence(wanted, plan["sequence"]):
                summary.update(passed=False, sequence_error=True)
            save(args.run / f"{args.action}.json", report)
            if not summary["passed"]:
                raise Blocked("对账失败，请检查明细和任务序列")
            return summary
    raise Blocked("未知动作")


def check_live(args, plan, source):
    """重新备份 SQLite 并比对原 PostgreSQL 基线与序列，出现增量时拒绝切换。"""
    from tempfile import TemporaryDirectory
    from pathlib import Path
    from .snapshot import backup

    with TemporaryDirectory(dir=args.run) as tmp:
        folder = Path(tmp) / "fresh"
        backup(args.source, folder)
        fresh, issues = read_source(folder / "history.sqlite")
    with connect("live") as (conn, _):
        live, seq = read_target(conn), sequence(conn)
    report = reconcile(plan["baseline"], live, {})
    report["sqlite_changed"] = bool(issues or fresh != source)
    report["sequence_changed"] = seq != plan["sequence"]
    save(args.run / "live.json", report)
    if report["sqlite_changed"] or report["sequence_changed"] or not report["summary"]["passed"]:
        raise Blocked("原库出现增量或任务序列变化，请重新建立候选库")
    return dict(live_unchanged=True, baseline=digest(live), sequence=seq)

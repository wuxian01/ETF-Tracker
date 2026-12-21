"""只插入试算通过且尚未提交的行。"""
import json

from app.store import collection_lock
from .records import read_target
from .snapshot import Blocked, FIELDS, digest, save


def sequence(conn):
    """返回任务序列的当前值和调用标志，两者共同决定下一个编号。"""
    return list(conn.exec_driver_sql("select last_value,is_called from ingest_run_id_seq").one())


def expected(source, plan):
    """合并源数据与试算基线，重叠键沿用已核准的目标记录。"""
    return {t: rows | plan["baseline"][t] for t, rows in source.items()}


def batches(source, plan, size):
    """按依赖顺序分表生成待插入键的稳定批次，每批最多 size 行。"""
    for t, rows in source.items():
        keys = sorted(rows.keys() - plan["baseline"][t].keys())
        for start in range(0, len(keys), size):
            yield t, keys[start:start + size]


def final_sequence(rows, original):
    """计算导入后安全的任务序列状态，保留已领先的编号。"""
    highest = max((r["id"] for r in rows["ingest_run"].values()), default=0)
    last, called = original
    return [highest, True] if highest >= last + int(called) else original


def validate_progress(conn, db, plan, source, log, resume, size):
    """复核候选库身份、已提交前缀和序列，返回可续跑的进度与批次，发现计划外变化则阻断。"""
    if db != plan["database"] or not plan["passed"]:
        raise Blocked("候选库身份变化或未通过试算")
    initial = dict(plan=digest(plan), size=size, completed=0, done=False)
    state = initial
    if resume:
        if not log.is_file():
            raise Blocked("无法续跑，缺少进度文件")
        state = json.loads(log.read_text())
        if state["plan"] != initial["plan"] or state["size"] != size:
            raise Blocked("进度文件与试算不符")
    elif log.exists():
        raise Blocked("目录已有进度，请使用 resume")
    actual, seq = read_target(conn), sequence(conn)
    prefix = {t: rows.copy() for t, rows in plan["baseline"].items()}
    work = list(batches(source, plan, size))
    if not 0 <= state["completed"] <= len(work):
        raise Blocked("非法进度")
    for t, keys in work[:state["completed"]]:
        prefix[t].update({k: source[t][k] for k in keys})
    # 提交后、进度落盘前中断时，最多允许领先一个完整批次。
    if resume and actual != prefix and state["completed"] < len(work):
        t, keys = work[state["completed"]]
        prefix[t].update({k: source[t][k] for k in keys})
        state["completed"] += 1
    allowed = [plan["sequence"]]
    if resume and state["completed"] == len(work):
        allowed.append(final_sequence(prefix, plan["sequence"]))
    if actual != prefix or seq not in allowed:
        raise Blocked("候选库基线、序列或已提交批次发生计划外变化")
    return state, work


def insert_batch(conn, t, records):
    """在调用方事务中按固定列序插入一批记录，键冲突时由数据库拒绝。"""
    cols = FIELDS[t]
    sql = f"insert into {t} ({','.join(cols)}) values ({','.join(['%s'] * len(cols))})"
    conn.exec_driver_sql(sql, [tuple(r[c] for c in cols) for r in records])


def execute(conn, db, plan, source, folder, *, resume=False, size=500):
    """持有会话锁分批导入并保存进度，核对全表后校准序列，返回本次新增量和完成状态。"""
    log = folder / "progress.json"
    inserted = 0
    with collection_lock(conn) as acquired:
        if not acquired:
            raise Blocked("同库已有导入或采集任务")
        with conn.begin():
            state, work = validate_progress(conn, db, plan, source, log, resume, size)
        save(log, state)
        for i in range(state["completed"], len(work)):
            t, keys = work[i]
            records = [source[t][k] for k in keys]
            with conn.begin():
                conn.exec_driver_sql("set transaction read write")
                insert_batch(conn, t, records)
            # 事务已提交后才能推进文件游标，否则回滚的记录会在续跑时被跳过。
            inserted += len(records)
            state.update(completed=i + 1, table=t, last=keys[-1], count=len(keys), checksum=digest(records))
            save(log, state)

        with conn.begin():
            conn.exec_driver_sql("set transaction read write")
            all_rows = expected(source, plan)
            if read_target(conn) != all_rows:
                raise Blocked("写入后记录不一致")
            end = final_sequence(all_rows, plan["sequence"])
            current = sequence(conn)
            if current not in (plan["sequence"], end):
                raise Blocked("任务序列在导入期间变化")
            # 序列变更不会随事务回滚，必须等全表核对完成后再向前校准。
            if current != end:
                conn.exec_driver_sql("select setval('ingest_run_id_seq',%s,true)", (end[0],))
        state.update(done=True, sequence=end)
        save(log, state)
    return dict(inserted=inserted, batches=len(work), sequence=end, done=True)

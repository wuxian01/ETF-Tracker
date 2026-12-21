"""只插入试算通过且尚未提交的行。"""
import json

from app.store import collection_lock
from .records import read_target
from .snapshot import Blocked, FIELDS, digest, save


def sequence(conn):
    return list(conn.exec_driver_sql("select last_value,is_called from ingest_run_id_seq").one())


def expected(source, plan):
    return {t: rows | plan["baseline"][t] for t, rows in source.items()}


def batches(source, plan, size):
    for t, rows in source.items():
        keys = sorted(rows.keys() - plan["baseline"][t].keys())
        for start in range(0, len(keys), size):
            yield t, keys[start:start + size]


def final_sequence(rows, original):
    highest = max((r["id"] for r in rows["ingest_run"].values()), default=0)
    last, called = original
    return [highest, True] if highest >= last + int(called) else original


def validate_progress(conn, db, plan, source, log, resume, size):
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
    cols = FIELDS[t]
    sql = f"insert into {t} ({','.join(cols)}) values ({','.join(['%s'] * len(cols))})"
    conn.exec_driver_sql(sql, [tuple(r[c] for c in cols) for r in records])


def execute(conn, db, plan, source, folder, *, resume=False, size=500):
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
            if current != end:
                conn.exec_driver_sql("select setval('ingest_run_id_seq',%s,true)", (end[0],))
        state.update(done=True, sequence=end)
        save(log, state)
    return dict(inserted=inserted, batches=len(work), sequence=end, done=True)

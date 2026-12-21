"""SQLite 与 PostgreSQL 以相同的键、单位和十进制表示进行比较。"""
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from app.store import SHANGHAI
from .snapshot import FIELDS, KEYS, SCHEMA, encode, readonly

NUMBERS = set("open high low close volume amount pct_chg price prev_close pct iopv premium shares nav flow".split())
INTS = {"id", "rows", "cover", "in_pool", "is_open", "sort_order"}
DAYS = {"trade_date", "target_date", "listed_date", "effective_from", "effective_to"}


def normalize(t, col, value):
    if value is None:
        if col + "?" in SCHEMA[t].split():
            return None
        raise ValueError("必填字段缺失")
    if col in NUMBERS:
        n = Decimal(str(value))
        if not n.is_finite():
            raise ValueError("数值非有限")
        s = format(n, "f")
        return "0" if not n else (s.rstrip("0").rstrip(".") if "." in s else s)
    if col in INTS:
        n = int(str(value))
        bits = 64 if col == "id" else 32
        if not -(2 ** (bits - 1)) <= n < 2 ** (bits - 1):
            raise ValueError("整数越界")
        if col in {"cover", "in_pool", "is_open"} and n not in (0, 1):
            raise ValueError("非法标志位")
        return n
    if col in DAYS:
        return date.fromisoformat(str(value)).isoformat()
    if col.endswith("_at") or col == "ts":
        dt = datetime.fromisoformat(str(value))
        dt = dt.astimezone(SHANGHAI) if dt.tzinfo else dt.replace(tzinfo=SHANGHAI)
        return (dt.replace(tzinfo=None) if col == "ts" else dt).isoformat()
    if not isinstance(value, str) or "\x00" in value:
        raise ValueError("文本类型非法")
    if not value.strip() and col + "?" not in SCHEMA[t].split():
        raise ValueError("必填文本为空")
    return value


def key(t, row):
    return encode([row[c] for c in KEYS[t].split()])


def read_source(path):
    data = {t: {} for t in FIELDS}
    issues = []
    with readonly(path, frozen=True) as db:
        for t, cols in FIELDS.items():
            for i, values in enumerate(db.execute(f"select {','.join(cols)} from {t}"), 1):
                raw = dict(zip(cols, values))
                row = {}
                try:
                    for c, v in raw.items():
                        row[c] = normalize(t, c, v)
                    k = key(t, row)
                    if k in data[t]:
                        c = KEYS[t]
                        raise ValueError("重复业务键")
                    if t == "bar" and row["freq"] == "1d" and not row["ts"].endswith("T00:00:00"):
                        c = "ts"
                        raise ValueError("日线时点须为零点")
                    data[t][k] = row
                except (ValueError, InvalidOperation, OverflowError) as e:
                    issues.append(dict(table=t, line=i, field=c, reason=str(e) or "字段类型错误",
                                       key=[str(raw[x]) for x in KEYS[t].split()]))
    batches = {r["batch_id"] for r in data["ingest_run"].values()}
    jobs = {(r["batch_id"], r["job"]) for r in data["ingest_run"].values()}
    for t, rows in data.items():
        for k, r in list(rows.items()):
            field = None
            if t in {"bar", "watchlist", "benchmark_link", "quote_latest", "share_daily", "nav_daily",
                     "flow_daily"} and encode([r["code"]]) not in data["instrument"]:
                field = "code"
            if t == "raw_file" and (r["batch_id"], r["job"]) not in jobs:
                field = "batch_id/job"
            if t in {"share_daily", "nav_daily"} and r["batch_id"] is not None and r["batch_id"] not in batches:
                field = "batch_id"
            if field:
                issues.append(dict(table=t, key=k, field=field, reason="引用不存在"))
                del rows[k]
    return data, issues


def read_target(conn):
    data = {}
    for t, cols in FIELDS.items():
        data[t] = {}
        for values in conn.exec_driver_sql(f"select {','.join(cols)} from {t}"):
            row = {c: normalize(t, c, v) for c, v in zip(cols, values)}
            data[t][key(t, row)] = row
    return data


def classify(source, baseline, issues):
    counts, conflicts, existing, extras = {}, [], [], {}
    for t, rows in source.items():
        base = baseline[t]
        extras[t] = sorted(base.keys() - rows.keys())
        info = counts[t] = dict(new=len(rows.keys() - base.keys()), same=0,
                               target_only=len(extras[t]), conflicts=0,
                               rejected=sum(e["table"] == t for e in issues))
        for k in sorted(rows.keys() & base.keys()):
            changed = [c for c in FIELDS[t] if rows[k][c] != base[k][c]]
            if t == "instrument" and changed == ["updated_at"]:
                existing.append(k)
            elif changed:
                conflicts.append(dict(table=t, key=k, fields=changed, reason="同键异值"))
                info["conflicts"] += 1
                continue
            info["same"] += 1
    return dict(counts=counts, rejected=issues, conflicts=conflicts, target_only=extras,
                retained_instrument_times=existing, passed=not (issues or conflicts))

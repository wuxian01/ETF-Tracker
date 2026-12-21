"""离线备份与清单。字段顺序和键均来自 0001_pg，禁止从输入拼接标识符。"""
import hashlib
import json
import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from app.store import now_iso

# ? 为可空字段。声明顺序也是导入顺序。
SCHEMA = {
    "instrument": "code name asset_type market index_name? in_pool holders? listed_date? updated_at",
    "trading_calendar": "market trade_date is_open",
    "ingest_run": "id job target_date source status rows? note? batch_id started_at finished_at?",
    "watchlist": "code group_name sort_order added_at",
    "benchmark_link": "code index_name effective_from effective_to? source?",
    "bar": "code freq ts open? high? low? close? volume? amount? pct_chg? adj source raw_hash? ingested_at",
    "quote_latest": "code price? prev_close? pct? iopv? premium? volume? amount? quote_time? fetched_at source status",
    "share_daily": "code trade_date shares? source batch_id? status ingested_at",
    "nav_daily": "code trade_date nav? source batch_id? status ingested_at",
    "raw_file": "batch_id job code? path sha256 rows created_at",
    "flow_daily": "code trade_date flow? cover method computed_at",
}
FIELDS = {t: cols.replace("?", "").split() for t, cols in SCHEMA.items()}
KEYS = {
    "instrument": "code", "trading_calendar": "market trade_date", "ingest_run": "id",
    "watchlist": "code", "benchmark_link": "code index_name effective_from",
    "bar": "code freq ts adj", "quote_latest": "code", "share_daily": "code trade_date source",
    "nav_daily": "code trade_date source", "raw_file": "batch_id job code",
    "flow_daily": "code trade_date method",
}
DATES = dict(zip(SCHEMA, "listed_date trade_date target_date added_at effective_from ts "
                         "fetched_at trade_date trade_date created_at trade_date".split(), strict=True))


class Blocked(ValueError):
    """可安全显示的迁移阻断原因。"""


def encode(obj):
    """将对象序列化为键顺序固定的紧凑 JSON，拒绝非有限数值。"""
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(obj):
    """计算规范化 JSON 的 SHA-256 摘要，供跨库和跨批次核对。"""
    return hashlib.sha256(encode(obj).encode()).hexdigest()


def save(path, obj):
    """在同目录写入并同步临时文件，再原子替换报告或进度文件。"""
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False, encoding="utf8") as f:
        f.write(encode(obj) + "\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)


def readonly(path, *, frozen=False):
    """返回自动关闭的只读 SQLite 连接，仅对静止备份启用不可变模式。"""
    suffix = "?mode=ro&immutable=1" if frozen else "?mode=ro"
    return closing(sqlite3.connect(path.resolve(strict=True).as_uri() + suffix, uri=True))


def inspect_backup(path):
    """检查快照完整性和表结构，生成包含校验值、行数及日期范围的清单。"""
    with path.open("rb") as f:
        sha = hashlib.file_digest(f, "sha256").hexdigest()
    with readonly(path, frozen=True) as db:
        if db.execute("pragma integrity_check").fetchall() != [("ok",)]:
            raise Blocked("SQLite 完整性检查失败")
        version = db.execute("pragma user_version").fetchone()[0]
        schema = dict(db.execute("select name,sql from sqlite_master where type='table' "
                                 "and name not like 'sqlite_%'"))
        if version != 0 or schema.keys() != FIELDS.keys():
            raise Blocked("SQLite 版本或表集合不兼容")
        tables = {}
        for t, cols in FIELDS.items():
            if {r[1] for r in db.execute(f"pragma table_info({t})")} != set(cols):
                raise Blocked(f"{t} 字段不兼容")
            day = DATES[t]
            n, first, last = db.execute(
                f"select count(*),min({day}),max({day}) from {t}").fetchone()
            tables[t] = dict(count=n, first=first, last=last)
        return dict(user_version=version, sqlite=sqlite3.sqlite_version, schema=digest(schema),
                    sha256=sha, tables=tables)


def backup(source: Path, folder: Path):
    """在线复制已提交的 SQLite 数据至新目录，写入只读快照和清单，目录已存在时拒绝覆盖。"""
    folder.mkdir(mode=0o700, parents=True, exist_ok=False)
    path = folder / "history.sqlite"
    with readonly(source) as db, closing(sqlite3.connect(path)) as dest:
        # 通过在线备份读取已提交的 WAL 内容，单独复制主文件可能漏掉最近的写入。
        db.backup(dest)
        dest.execute("pragma journal_mode=delete")
    path.chmod(0o400)
    manifest = inspect_backup(path)
    save(folder / "manifest.json", dict(manifest, created=now_iso()))
    return manifest


def checked(folder):
    """重新核验快照与清单，返回文件路径和摘要，内容不符时阻断。"""
    manifest = json.loads((folder / "manifest.json").read_text())
    manifest.pop("created")
    path = folder / "history.sqlite"
    actual = inspect_backup(path)
    if actual != manifest:
        raise Blocked("备份与清单不一致，请重新备份")
    return path, actual["sha256"]

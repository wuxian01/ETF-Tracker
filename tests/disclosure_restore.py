"""独立运行的恢复演练。仅使用临时 PostgreSQL 容器及合成 PDF。"""
from contextlib import contextmanager
import json
from pathlib import Path
import secrets
from shutil import copytree
from subprocess import run
from tempfile import TemporaryDirectory
from unittest.mock import patch

from sqlalchemy.schema import CreateSchema

from app import config, store
from app.disclosure.archive import stage
from app.disclosure.audit import audit
from app.disclosure.review import review
from app.ingest.jobs import sync_instruments
from tests.conftest import migrate
from tests.disclosure_samples import samples


def docker(*args, payload=None):
    """通过参数数组调用 Docker，原样传输备份字节，不经过终端文本编码。"""
    return run(["docker", *args], input=payload, capture_output=True, check=True).stdout


@contextmanager
def isolated_server():
    """用项目固定的 PostgreSQL 17 镜像启动临时实例，退出时只停止本次创建的容器。

    不读取业务连接。使用随机本机端口、临时密码和内存数据卷，
    两个测试库都随容器退出而销毁，不会向现有实例发送建库或清库命令。
    """
    settings = json.loads(docker("compose", "config", "--format", "json"))
    image = settings["services"]["db"]["image"]
    password = secrets.token_hex(24)
    cid = docker("run", "--rm", "--pull=never", "-d", "--tmpfs", "/var/lib/postgresql/data",
                 "-p", "127.0.0.1::5432", "-e", f"POSTGRES_PASSWORD={password}",
                 "-e", "POSTGRES_DB=source_test", image).decode().strip()
    try:
        # 等待 TCP 可用，避免把初始化期间的临时 Unix 套接字误判为就绪。
        docker("exec", cid, "sh", "-ec",
               "for i in $(seq 1 45); do pg_isready -h 127.0.0.1 -U postgres -d source_test && exit 0; sleep 1; done; exit 1")
        docker("exec", cid, "createdb", "-U", "postgres", "restore_test")
        port = int(docker("port", cid, "5432/tcp").split(b":")[-1])
        yield cid, f"postgresql+psycopg://postgres:{password}@127.0.0.1:{port}/"
    finally:
        docker("stop", cid)


def snapshot(conn, manifest):
    """逐行读取四表及迁移版本，连同从原件重算的审计结果一起比较。"""
    tables = ("alembic_version", "institution", "disclosure_report", "disclosure_review",
              "institutional_holding")
    # 固定表名和稳定排序允许精确比较时间、原始字符串、历史决定与数值。
    rows = {t: store.query(conn, f'SELECT * FROM "{t}" ORDER BY 1,2' if t != "alembic_version"
                           else 'SELECT * FROM alembic_version').all() for t in tables}
    return rows, audit(conn, manifest)


def rehearse(root, cid, url):
    """在两个独立空库之间演练逻辑备份和私有文件恢复，差异导致演练失败。

    使用随机同名 schema 和专用连接。模拟一次录入纠错，确保恢复后
    不仅可以重新读出最新八项，还能找回旧决定及对应的两条明细。
    """
    schema = "case_" + secrets.token_hex(8)
    options = "-c search_path=" + schema
    source = store.build_engine(url + "source_test", options=options)
    target = store.build_engine(url + "restore_test", options=options)
    manifest, forms = samples(root)
    try:
        with source.begin() as conn:
            assert conn.exec_driver_sql("SELECT current_database()").scalar_one() == "source_test"
            conn.execute(CreateSchema(schema))
        migrate(source)
        with source.connect() as conn, patch.object(config, "RAW_DIR", root / "source"):
            sync_instruments(conn)
            with store.collection_lock(conn) as acquired:
                assert acquired
                reports = stage(manifest, root, conn)["results"]
                for form, item in zip(forms, reports, strict=True):
                    form["report_id"] = item["report_id"]
                    result = review(conn, form)
                forms[-1]["rows"][1]["quantity"] = "901"
                review(conn, dict(forms[-1], previous=result["review_id"], reason="模拟修订"))
            before = snapshot(conn, manifest)

        # PostgreSQL 不保存 PDF，必须同时复制原件并在另一根目录下执行核查。
        dump = docker("exec", cid, "pg_dump", "-U", "postgres", "-Fc", "-n", schema, "source_test")
        copytree(root / "source", root / "backup")
        docker("exec", "-i", cid, "pg_restore", "-U", "postgres", "--exit-on-error",
               "-d", "restore_test", payload=dump)
        copytree(root / "backup", root / "restored")
        with target.connect() as conn, patch.object(config, "RAW_DIR", root / "restored"):
            assert store.query(conn, "SELECT current_database() AS db").one().db == "restore_test"
            after = snapshot(conn, manifest)
            assert before == after and after[1]["passed"] == 8
            assert len(after[0]["disclosure_review"]) == 5
            print("PostgreSQL", store.query(conn, "SHOW server_version").one().server_version)
            print({t: len(values) for t, values in after[0].items()}, "核对通过", after[1]["passed"])
    finally:
        source.dispose()
        target.dispose()


if __name__ == "__main__":
    with TemporaryDirectory() as folder, isolated_server() as (container, prefix):
        rehearse(Path(folder), container, prefix)

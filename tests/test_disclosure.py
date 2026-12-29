"""在随机 PostgreSQL schema 和临时文件目录验证披露档案。"""
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect
from sqlalchemy.exc import IntegrityError

from app import config, store
from tests.conftest import migrate
from tests.disclosure_samples import EXPECTED, samples


def test_institution_keys(pg_engine):
    """在空业务库检查两家机构及外键，拒绝重复机构键和未登记代码。"""
    with pg_engine.connect() as conn:
        rows = store.query(conn, "SELECT id,name FROM institution")
        assert {r.id: r.name for r in rows} == config.HOLDERS
        # 每次失败单独回滚，第二个断言必须真正触发代码外键。
        with pytest.raises(IntegrityError), conn.begin():
            conn.exec_driver_sql("INSERT INTO institution VALUES ('huijin_am','重复')")
        with pytest.raises(IntegrityError, match="disclosure_report_code_fkey"), conn.begin():
            conn.exec_driver_sql("""INSERT INTO disclosure_report
                (code,kind,period_start,period_end,announced,acquired,platform,notice,title,batch,
                 directory,url,source,digest,pages) VALUES
                ('999999','annual','2025-01-01','2025-12-31','2026-03-01',now(),'x','1','x','b',
                 'd','u','official',repeat('a',64),1)""")


def test_preserve_history(pg_engine):
    """在含 18 张旧表的测试副本往返升级，整行比对金额、证据、业务键和摘要。"""
    def rollback_archive():
        """使用夹具的隔离连接回退，不能让迁移读取运行库地址。"""
        settings = Config("alembic.ini")
        with pg_engine.connect() as conn:
            settings.attributes["connection"] = conn
            command.downgrade(settings, "0003_history_coverage")

    def snapshot():
        """按行内容稳定排序，保留空表，便于发现任何意外的初始化写入。"""
        with pg_engine.connect() as conn:
            # 表名只来自隔离 schema 内 0003 的固定结构。
            return {name: conn.exec_driver_sql(
                f'SELECT to_jsonb(t)::text FROM "{name}" t ORDER BY 1').all() for name in old}

    rollback_archive()
    old = set(inspect(pg_engine).get_table_names()) - {"alembic_version"}
    assert len(old) == 18
    with pg_engine.begin() as conn:
        conn.exec_driver_sql("""INSERT INTO instrument(code,name,market,holders,updated_at)
            VALUES ('510300','模拟','SH','["huijin_am"]',now())""")
        conn.exec_driver_sql("""INSERT INTO bar(code,freq,ts,amount,source,ingested_at)
            VALUES ('510300','1d','2025-12-31',123456.789123,'模拟',now())""")
        conn.exec_driver_sql("""INSERT INTO quality_issue VALUES
            ('510300','份额','日期','v2','缺口','证据',NULL)""")
        conn.exec_driver_sql("INSERT INTO history_plan(id,definition,baseline) VALUES ('p','{}','{}')")
        conn.exec_driver_sql("""INSERT INTO history_snapshot(digest,plan,payload)
            VALUES ('abc','p','{"amount":"123456.789123"}')""")
    # 第二次往返可发现 downgrade 对旧表的破坏，以及标签误转持仓。
    before = snapshot()
    for _ in range(2):
        migrate(pg_engine)
        assert snapshot() == before
        with pg_engine.connect() as conn:
            assert not store.query(conn, "SELECT * FROM institutional_holding").all()
        rollback_archive()
        assert snapshot() == before
    migrate(pg_engine)


def test_dry_run(tmp_path, monkeypatch, capsys):
    """试算跨时区、缺件及不明转载，逐项返回问题且不创建新目录或数据库连接。"""
    import json
    from app.disclosure.__main__ import main

    manifest, _ = samples(tmp_path)
    one, two, three, four = manifest["reports"]
    two["published"] = "2026-08-29T16:30:00Z"
    manifest["reports"].extend([dict(one, announced=None), dict(two, start="2026-07-01"),
                                dict(one, published="2026-03-30T18:00:00Z")])
    three["file"] = "missing.pdf"
    four["source"] = "mirror"
    path = tmp_path / "batch.json"
    path.write_text(json.dumps(manifest))
    monkeypatch.setattr(store, "connect", None)
    monkeypatch.setattr(config, "RAW_DIR", tmp_path / "private")
    before = list(tmp_path.iterdir())
    assert main(["stage", str(path), "--root", str(tmp_path), "--dry-run"]) == 1
    rows = json.loads(capsys.readouterr().out)["results"]
    assert rows[0]["published"] is None and "00:30:00+08" in rows[1]["published"]
    assert [r["error"] for r in rows[2:]] == ["file", "mirror_check", "announced", "period", "published"]
    assert before == list(tmp_path.iterdir())


def test_archive_files(tmp_path, monkeypatch):
    """用同文异链、目录外链接及损坏文件验证原子发布，断写后不应出现残件。"""
    from hashlib import sha256
    from app.disclosure import evidence as ev

    monkeypatch.setattr(config, "RAW_DIR", tmp_path / "raw")
    source = tmp_path / "input"
    source.mkdir()
    manifest, _ = samples(source)
    item = manifest["reports"][0]
    data, body = ev.inspect_source(item, source)
    assert data["pages"] == 2
    (tmp_path / "secret").write_bytes(body)
    (source / "link").symlink_to(tmp_path / "secret")
    for filename in ("../secret", "link", str(tmp_path / "secret")):
        with pytest.raises(ev.Invalid, match="file"):
            ev.inspect_source(dict(item, file=filename), source)
    (source / "bad").write_bytes(b"fake")
    with pytest.raises(ev.Invalid, match="pdf"):
        ev.inspect_source(dict(item, file="bad", sha256=sha256(b"fake").hexdigest()), source)

    def fail_sync(fd):
        """模拟落盘中断，让异常发生在文件对外可见前。"""
        raise OSError("中断")

    with monkeypatch.context() as patch:
        patch.setattr(ev.os, "fsync", fail_sync)
        with pytest.raises(OSError):
            ev.persist(body, data["digest"])
    assert not list(ev.archive_dir().iterdir())
    for link in (item["url"], "https://example.org/copy"):
        info, content = ev.inspect_source(dict(item, url=link), source)
        ev.persist(content, info["digest"])
    assert ev.orphans(set()) == [item["sha256"]]
    assert ev.orphans({item["sha256"]}) == []


def test_stage_resume(pg_engine, tmp_path, capsys):
    """持锁时禁止导入，解锁后模拟一份外键失败。修复代码重跑只能新增缺失版本。"""
    import json
    from app.disclosure.__main__ import main
    from app.ingest.jobs import sync_instruments

    manifest, _ = samples(tmp_path)
    path = tmp_path / "batch.json"
    args = ["stage", str(path), "--root", str(tmp_path)]
    manifest["reports"][1]["code"] = "999999"
    path.write_text(json.dumps(manifest))
    with pg_engine.connect() as conn:
        sync_instruments(conn)
        with store.collection_lock(conn):
            assert main(args) == 2
            assert "busy" in capsys.readouterr().out
        # 失败时 PDF 已发布，续跑要复用原件并重新建立关联。
        assert main(args) == 1
        partial = json.loads(capsys.readouterr().out)
        assert partial["failed"] == 1 and partial["orphans"] == [manifest["reports"][1]["sha256"]]
        manifest["reports"][1]["code"] = "510300"
        path.write_text(json.dumps(manifest))
        assert main(args) == 0
        success = json.loads(capsys.readouterr().out)
        assert not success["orphans"]
        assert main(args) == 0
        assert success == json.loads(capsys.readouterr().out)
        assert len(store.query(conn, "SELECT * FROM disclosure_report").all()) == 4
        with store.collection_lock(conn) as acquired:
            assert acquired


def test_detail_rules(tmp_path):
    """逐项核对合成预期，覆盖跨页换算、零和未披露，拒绝模糊身份及错误单位。"""
    from app.disclosure.review import Invalid, details

    _, forms = samples(tmp_path)
    values = []
    for i, form in enumerate(forms):
        for row in details(form["rows"], config.HOLDERS, i+2):
            values.append((row["first_page"], row["state"],
                           None if row["shares"] is None else str(row["shares"])))
    assert values == EXPECTED
    a, b = forms[0]["rows"]
    # 机构名断行仍保留原文，比例不由持有量推算。
    changed = dict(a, first=1, name="中央汇金\n投资有限责任公司", percent=None, note="原表无比例")
    row = details([changed, b], config.HOLDERS, 2)[0]
    assert row["percent"] is None and row["last_page"] == 2 and row["shares"] == 12500
    for invalid in (dict(name="中央汇金"), dict(rank=11), dict(last=3), dict(quantity=None),
                    dict(quantity="-1"), dict(percent="NaN"), dict(quantity="Infinity"),
                    dict(unit="手"), dict(percent="100.01"), dict(percent=None),
                    dict(quantity="1,00"), dict(state="absent")):
        with pytest.raises(Invalid):
            details([dict(a, **invalid), b], config.HOLDERS, 2)
    with pytest.raises(Invalid, match="institutions"):
        details([a, a], config.HOLDERS, 2)


@pytest.fixture
def archived(pg_engine, tmp_path):
    """在隔离连接中登记四份空白文件，绑定模拟复核单，暂不签认。"""
    from app.disclosure.archive import stage
    from app.ingest.jobs import sync_instruments

    manifest, forms = samples(tmp_path)
    with pg_engine.connect() as conn:
        sync_instruments(conn)
        with store.collection_lock(conn) as acquired:
            assert acquired
            result = stage(manifest, tmp_path, conn)
        assert not result["failed"]
        for form, item in zip(forms, result["results"], strict=True):
            form["report_id"] = item["report_id"]
        yield conn, manifest, forms


def test_review(archived, tmp_path, capsys):
    """拒绝半份或匿名复核，验证通过后八行结果与空值约束，无失败残留。"""
    import json
    from app.disclosure.__main__ import main

    conn, _, forms = archived
    path = tmp_path / "review.json"
    first = forms[0]
    for invalid in (dict(reviewer=""), dict(reason=None), dict(rows=first["rows"][:1])):
        path.write_text(json.dumps(dict(first, **invalid)))
        assert main(["review", str(path)]) == 2
    assert not store.query(conn, "SELECT * FROM disclosure_review").all()
    for form in forms:
        path.write_text(json.dumps(form))
        assert main(["review", str(path)]) == 0
    results = store.query(conn, "SELECT * FROM institutional_holding").all()
    assert len(results) == 8 and sum(r.shares is None for r in results) == 4
    assert all(r.rank is None and r.percent is None for r in results if r.state != "listed")
    assert "测试夹具" not in capsys.readouterr().out


def test_revisions(archived, tmp_path):
    """重放撤回前的决定不得重新激活，公告更正独立建档，同公告异文阻止整组通过。"""
    from app.disclosure.archive import stage
    from app.disclosure.audit import versions
    from app.disclosure.review import Invalid, review

    conn, manifest, forms = archived
    first = forms[0]
    with store.collection_lock(conn) as acquired:
        assert acquired
        original = review(conn, first)
        changed = dict(first, previous=original["review_id"],
                       rows=[dict(first["rows"][0], quantity="2"), first["rows"][1]])
        updated = review(conn, changed)
        with pytest.raises(Invalid, match="previous"):
            review(conn, dict(changed, reason="旧单"))
        review(conn, dict(first, action="revoke", previous=updated["review_id"], rows=[]))
        assert review(conn, first)["replay"]
        assert versions(conn)[0][first["report_id"]].action == "revoke"
        quantities = store.query(conn, """SELECT shares FROM institutional_holding
            WHERE institution='huijin_inv' ORDER BY review_id""")
        assert [r.shares for r in quantities] == [12500, 20000]

        # 同一公告换文件，不能因最后取得就覆盖旧结果。人工排除后才能解除冲突。
        base, other, third, _ = manifest["reports"]
        ambiguous = dict(base, file=other["file"], sha256=other["sha256"])
        result = stage(dict(manifest, reports=[ambiguous]), tmp_path, conn)
        duplicate = result["results"][0]["report_id"]
        assert versions(conn)[1] == {first["report_id"], duplicate}
        review(conn, dict(first, report_id=duplicate, action="exclude", reason="误件", rows=[]))
        assert not versions(conn)[1]

        # 更正日期和报告归属均需检查，保留历史公告及旧决定。
        correction = dict(base, file=third["file"], sha256=third["sha256"], notice="new",
                          announced="2026-04-01", corrects=first["report_id"], correction_reason="更正公告")
        result = stage(dict(manifest, reports=[dict(correction, corrects=forms[1]["report_id"]),
                                               correction]), tmp_path, conn)
        assert result["failed"] == 1 and result["results"][0]["error"] == "corrects"
        records, conflicts = versions(conn)
        new = records[result["results"][1]["report_id"]]
        assert not conflicts and new.review_id is None
        assert records[new.corrects].announced.isoformat() == "2026-03-30"
        assert new.announced.isoformat() == "2026-04-01"


def test_audit(archived, tmp_path, monkeypatch, capsys):
    """禁网核对八项，模拟替换与缺件，验证不可用值不泄露且分母不缩小。"""
    import json
    import socket
    from app.disclosure.__main__ import main
    from app.disclosure.audit import audit
    from app.disclosure.evidence import archive_dir
    from app.disclosure.review import review

    conn, manifest, forms = archived
    monkeypatch.setattr(socket, "create_connection", None)
    assert audit(conn, manifest)["passed"] == 0
    with store.collection_lock(conn) as acquired:
        assert acquired
        for form in forms:
            review(conn, form)
    # 同一清单两次读取必须完全一致，不回显私有目录、链接和复核人。
    path = tmp_path / "batch.json"
    path.write_text(json.dumps(manifest))
    args = ["audit", "--manifest", str(path)]
    assert main(args) == 0
    text = capsys.readouterr().out
    assert main(args) == 0 and capsys.readouterr().out == text
    assert all(s not in text for s in (str(tmp_path), "example.org", "测试夹具"))
    result = json.loads(text)
    assert result["expected"] == result["passed"] == 8
    keys = [(r["code"], r["end"], r["report_id"], r["institution"]) for r in result["items"]]
    assert keys == sorted(keys)
    assert {r["shares"] for r in result["items"]} == {"0", "38.5", "12500", "900", None}

    one, two = [archive_dir() / (r["sha256"] + ".pdf") for r in manifest["reports"][:2]]
    one.unlink()
    two.write_bytes(b"changed")
    result = audit(conn, manifest)
    assert result["expected"] == 8 and result["passed"] == 4
    assert {r["error"] for r in result["items"]} == {"missing", "sha256", None}
    assert all(r["shares"] is None for r in result["items"] if r["error"])
    assert main(["audit", "--report-id", str(forms[0]["report_id"])]) == 1
    assert len(store.query(conn, "SELECT * FROM disclosure_review").all()) == 4
    manifest["reports"][0].pop("announced")
    assert audit(conn, manifest)["expected"] == 8


def test_mirror_and_conflict(archived, tmp_path):
    """未确认转载须待核，确认后相同原文不重复计数。异文冲突不能被单份审计绕过。"""
    from app.disclosure.archive import stage
    from app.disclosure.audit import audit
    from app.disclosure.review import review

    conn, manifest, forms = archived
    original, other = manifest["reports"][:2]
    mirror = dict(original, url="https://example.org/mirror", source="mirror", mirror_check="模拟版本比对")
    batch = dict(manifest, reports=[mirror])
    assert stage(batch, tmp_path)["results"][0]["error"] == "version_confirmed"
    mirror["version_confirmed"] = True
    with store.collection_lock(conn) as locked:
        assert locked
        review(conn, forms[0])
        assert stage(batch, tmp_path, conn)["results"][0]["report_id"] == forms[0]["report_id"]
        both = dict(batch, reports=[original, mirror])
        assert audit(conn, both)["passed"] == 2
        # 改用另一份合成文件制造同一公告下的相互矛盾证据。
        changed = dict(original, file=other["file"], sha256=other["sha256"])
        stage(dict(batch, reports=[changed]), tmp_path, conn)
        result = audit(conn, report_id=forms[0]["report_id"])
        assert result["passed"] == 0
        assert all(x["error"] == "conflict" and x["shares"] is None for x in result["items"])

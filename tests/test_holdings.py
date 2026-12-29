"""使用合成档案与隔离 PostgreSQL 验证机构持仓回看。"""
from datetime import date
from decimal import Decimal
import json

import pytest
from fastapi import HTTPException
from starlette.datastructures import QueryParams

from app.api import holdings as h, main
from fastapi.testclient import TestClient
from tests.holdings_samples import AS_OF, BASE, CODE, END, decide, freeze_pair, pair, report

CLIENT = TestClient(main.app)
API = "/api/v2/holdings"


def test_contract():
    """固定上海周一验证默认日为周日，非法参数逐一定位，长小数不能先转为浮点。"""
    today = date(2026, 9, 7)
    result = h.filters(QueryParams("code=000001&compare=yearAgo&periodEnd=2026-06-30"), today)
    assert result["asOf"] == "2026-09-06" and result["code"] == "000001"
    for query in ("code=a", "asOf=2026-09-07", "asOf=2026-09-08", "periodEnd=2026-12-31",
                  "periodEnd=2026-03-31", "compare=previous&compare=yearAgo", "code=",
                  "institution=unknown", "bad=yes", "snapshotId=", "compare=month"):
        with pytest.raises(HTTPException) as error:
            h.filters(QueryParams(query), today)
        assert error.value.status_code == 422
        assert error.value.detail == dict(code="invalid_parameter", parameter=query.split("=")[0])
    # 直接读取传输字节，以免客户端的浮点舍入掩盖服务端精度损失。
    for value in (Decimal("9007199254740993.01"), None, Decimal(0)):
        row = json.loads(h.encode(h.exact("shares", value)), parse_float=Decimal)
        assert row["shares"] == value
        assert row["sharesText"] == (None if value is None else str(value))


@pytest.fixture
def archive(pg_engine, tmp_path):
    """将临时原件目录和测试连接交给用例，禁止复用业务库或真实文件。"""
    with pg_engine.connect() as conn:
        yield conn, tmp_path


def test_fixture(archive):
    """从归档重读两家跨年数据，检验手算的零、单位和两种未披露状态。"""
    from app.disclosure.audit import audit

    conn, root = archive
    a, b = pair(conn, root)
    c = report(conn, root, CODE, "2024-06-30", ["absent", "60"])
    d = report(conn, root, "510300", END, ["no_table", "no_table"])
    manifest = dict(version=1, batch="test", reports=[r["item"] for r in (a, b, c, d)])
    result = audit(conn, manifest)
    assert result == audit(conn, manifest) and result["passed"] == 8
    assert [r["shares"] for r in result["items"]] == [60, None, Decimal("38.5"), 12500, 0, 13000, None, None]
    assert result["items"][1]["state"] == "absent" and result["items"][-1]["state"] == "no_table"




def test_dates(archive):
    """上海周日结束前恰见同日更正，未来冲突及晚一秒冻结的批次均不在集合内。"""
    from app.disclosure.evidence import verify_copy

    conn, root = archive
    a, b = pair(conn, root)
    c = report(conn, root, CODE, END, ["15", "20"], corrects=b["form"]["report_id"],
               correction_reason="模拟", notice="N2", published="2025-08-30T15:59:59Z")
    d = report(conn, root, CODE, END, ["10", "2"], announced="2025-09-01",
               published="2025-08-31T16:00:00Z")
    decide(conn, c, "revoke")
    past = freeze_pair(conn, "2025-08-31T15:59:59Z")
    future = freeze_pair(conn, "2025-08-31T16:00:00Z")
    for item in [a, b, c, d]:
        verify_copy(item["item"]["sha256"])
    assert conn.exec_driver_sql("""SELECT digest FROM disclosure_report
        WHERE announced <= '2025-08-31' ORDER BY id""").scalars().all() == [
            v["item"]["sha256"] for v in (a, b, c)]
    ident, payload = conn.exec_driver_sql("""SELECT digest,payload FROM history_snapshot
        WHERE created_at < '2025-09-01T00:00:00+08:00'""").one()
    assert ident == past != future and payload["events"][0]["ratio"] == "2"
    assert [v["value"] for v in payload["values"]] == ["1000000", "1100000"]


def test_visibility(archive):
    """从日期公告前后到跨时区午夜，比较全部可见输入，未来版本不能影响任一行和选项。"""
    conn, root = archive
    pair(conn, root)
    assert not h.visible(conn, "2025-03-29")
    assert list(h.visible(conn, "2025-03-30")) == [(CODE, BASE)]
    before = h.visible(conn, "2025-08-31")
    assert len(before) == 2 and before[CODE, BASE][0]["published"] is None
    conn.rollback()
    for code in (CODE, "999999"):
        report(conn, root, code, END, ["1", "2"], announced=AS_OF, published="2025-08-31T16:00:00Z")
    assert h.visible(conn, "2025-08-31") == before
    assert h.visible(conn, "2025-08-31", "999999") == h.visible(conn, "2025-08-31", "888888") == {}
    assert len(h.visible(conn, AS_OF)[CODE, END]) == 2


def selected(conn, day=AS_OF):
    """读取一只合成中报并结束查询事务，便于后续用归档入口补充新决定。"""
    rows = h.visible(conn, day)[CODE, END]
    conn.rollback()
    return h.resolve(rows)


def test_chain(archive):
    """同公告异文先冲突，排除后纠错；更正未核、退回和撤回均禁止回落。"""
    conn, root = archive
    _, old = pair(conn, root)
    wrong = report(conn, root, CODE, END, ["3", "4"])
    assert selected(conn) == ("conflict", None)
    decide(conn, wrong, "exclude")
    old["form"]["rows"][0]["quantity"] = "888"
    decide(conn, old, "approve")
    # 人工纠错沿用原公告日期，但正式更正须到其公告日才遮蔽旧版。
    assert selected(conn)[1]["entries"]["huijin_inv"].shares == 888
    args = dict(corrects=old["form"]["report_id"], correction_reason="模拟更正", announced=AS_OF)
    new = report(conn, root, CODE, END, ["1", "2"], notice="N2", approved=False, **args)
    assert selected(conn, "2025-08-31")[0] == "approved" and selected(conn)[0] == "pending"
    for action, result in [("return", "return"), ("approve", "approved"), ("revoke", "revoke")]:
        decide(conn, new, action)
        status, tail = selected(conn)
        assert status == result and tail["notice"] == "N2"
    branch = report(conn, root, CODE, END, ["1", "2"], notice="N3", **args)
    assert selected(conn)[0] == "conflict"
    decide(conn, branch, "exclude")
    decide(conn, old, "exclude")
    assert selected(conn)[0] == "conflict"


def test_different_start(archive):
    """同一中报期末的不同起始日不可误合并，即便两次份额一致。"""
    conn, root = archive
    pair(conn, root)
    report(conn, root, CODE, END, ["13000", "0"], start="2025-02-01", notice="NEW")
    assert selected(conn)[0] == "conflict"


def test_file_and_privacy(archive):
    """核验转载来源与隐私，单件被换、移走和目录离线分别降级，不影响完好的另一期。"""
    from app.disclosure.evidence import archive_dir

    conn, root = archive
    a, _ = pair(conn, root)
    report(conn, root, "510300", END, ["absent", "3"], source="mirror", mirror_check="内部核对",
           version_confirmed=True, url="https://example.org/x?token=private")
    groups = h.visible(conn, AS_OF)

    def read(code=CODE, day=BASE):
        """每次模拟新请求，不能复用之前成功的文件检查。"""
        return h.endpoint(groups[code, day], day, "huijin_inv", {})

    mirror = read("510300", END)
    assert mirror["evidence"]["source"] == "mirror" and mirror["evidence"]["url"] is None
    for word in ["内部核对", "私有备注", "private", "测试夹具", "report_id", str(root), "review"]:
        assert word not in h.encode(mirror)
    assert read()["evidence"]["url"] == a["item"]["url"]
    for url in ["javascript:x", "https://127.0.0.1/a.pdf", "https://user@www.sse.com.cn/disclosure/a.pdf",
                "https://www.sse.com.cn/disclosure/../a.pdf", a["item"]["url"] + "?token=x"]:
        assert h.public_link(url) is None
    # 用文件系统变化模拟挂载异常，无需写入报告状态。
    path = archive_dir() / (a["item"]["sha256"] + ".pdf")
    path.write_bytes(b"broken")
    assert read()["state"] == "file_changed" and read()["shares"] is None
    path.rename(root / "moved")
    assert read()["state"] == "file_missing" and read(CODE, END)["shares"] == 13000
    archive_dir().rename(root / "offline")
    assert read(CODE, END)["state"] == "archive_unavailable"
    groups[CODE, END][0]["entries"].pop("huijin_am")
    assert read(CODE, END)["state"] == "incomplete"


def lookup(conn, **changes):
    """按统一截止日查询合成档案，可覆盖单个筛选并保留真实参数校验。"""
    return h.query(conn, QueryParams(dict({"asOf": AS_OF}, **changes)))


def test_periods(archive):
    """两期并集兼顾基期独有的代码，单只缺年报时只允许显式切换上年同期。"""
    conn, root = archive
    assert not lookup(conn)["rows"]
    conn.rollback()
    report(conn, root, CODE, "2024-06-30", ["4", "absent"])
    report(conn, root, CODE, END, ["7", "5"])
    report(conn, root, "510300", BASE, ["no_table", "no_table"])
    data = lookup(conn)
    assert data["baseEnd"] == BASE and data["filters"]["periodEnd"] == END
    assert [(r["code"], r["institution"]) for r in data["rows"]] == [
        (c, i) for c in [CODE, "510300"] for i in ["huijin_am", "huijin_inv"]]
    assert data["rows"][0]["base"]["state"] == data["rows"][-1]["current"]["state"] == "missing"
    one = lookup(conn, code=CODE, institution="huijin_inv", compare="yearAgo")
    assert one["baseEnd"] == "2024-06-30" and len(one["rows"]) == 1
    assert [p["shares"] for p in one["timeline"][0]["points"]] == [None, None, None, 4, None, 7]
    empty = lookup(conn, periodEnd="2022-06-30")
    assert empty["filters"]["periodEnd"] == "2022-06-30" and not empty["rows"]
    assert not lookup(conn, code="999999")["timeline"]


def test_precision(archive):
    """以独立手算答案验证万份、跨精度小数和正负零，未列名、无表与缺报各有原因。"""
    conn, root = archive
    pair(conn, root)
    for code, start, end in [
        ("000002", ["12500", "13000"], ["0", "12500"]),
        ("000003", ["1.50", "0.01"], ["1.50", "123456789012345678901234567890.02"]),
        ("000004", ["absent", "1"], ["2", "absent"]),
        ("000005", ["3", "4"], ["no_table", "no_table"]),
    ]:
        report(conn, root, code, BASE, start)
        report(conn, root, code, END, end)
    report(conn, root, "000006", BASE, ["1", "2"])
    data = lookup(conn)
    assert data["summary"] == dict(total=12, listed=7, comparable=6, unavailable=2, undisclosed=3)
    rows = data["rows"]
    assert [r["deltaShares"] for r in rows] == [
        Decimal("-38.5"), 500, -500, -12500, Decimal("123456789012345678901234567890.01"), 0,
        None, None, None, None, None, None]
    assert [r["reasons"] for r in rows[6::2]] == [
        {"current": "absent"}, {"current": "no_table"}, {"current": "missing"}]
    assert rows[7]["reasons"] == {"base": "absent"}


def test_reference(archive):
    """完整池优先，未来批次与未知批次同错，休市、场内和冲突只影响参考列。"""
    conn, root = archive
    pair(conn, root)
    assert lookup(conn)["snapshot"] is None
    conn.rollback()
    first = freeze_pair(conn)
    future = freeze_pair(conn, "2025-09-02T00:00:00+08:00")
    short = freeze_pair(conn, start=END)
    closed = freeze_pair(conn, closed=True, sample=True)
    limited = freeze_pair(conn, sample=True, scope="场内")
    conflict = freeze_pair(conn, issues=[dict(kind="份额", code=CODE, key_text=END)], sample=True)
    later = freeze_pair(conn, "2025-09-01T23:00:00+08:00", sample=True, event="2025-09-02")
    result = lookup(conn)
    assert result["snapshot"]["id"] == first
    row = result["rows"][1]
    assert [row[k]["fundShares"] for k in ("base", "current")] == [1000000, 1100000]
    assert row["conversion"] == "risk" and row["current"]["percent"] == Decimal("42.62")
    # 先检验请求级错误，再确认单字段异常只会降级旁列。
    for key, status in [(future, 404), ("a"*64, 404), (short, 422)]:
        with pytest.raises(HTTPException) as error:
            lookup(conn, snapshotId=key)
        assert error.value.status_code == status and error.value.detail["parameter"] == "snapshotId"
    for key, side, reason in [(closed, "base", "closed"), (limited, "current", "scope"),
                              (conflict, "current", "quality")]:
        row = lookup(conn, snapshotId=key)["rows"][1]
        assert row[side]["fundState"] == reason and row[side]["fundShares"] is None
        assert row["deltaShares"] == 500
    assert lookup(conn, snapshotId=later)["rows"][1]["conversion"] == "unverified"
    conn.exec_driver_sql("UPDATE source_observation SET factor=1 WHERE ts=%s", (END,))
    assert lookup(conn)["rows"][1]["current"]["fundState"] == "unit"
    conn.exec_driver_sql("DELETE FROM source_observation")
    assert lookup(conn)["rows"][1]["current"]["fundState"] == "evidence"


def test_http(archive):
    """仅添加未来公告后响应字节不变，合法空查、参数错误、缺表与旧接口独立处理。"""
    conn, root = archive
    params = dict(asOf="2025-08-31")
    empty = CLIENT.get(API, params=params)
    assert empty.status_code == 200 and empty.json()["rows"] == []
    pair(conn, root)
    before = CLIENT.get(API, params=params)
    assert before.json()["summary"]["total"] == 2
    for code in (CODE, "000003"):
        report(conn, root, code, END, ["1", "2"], announced=AS_OF)
    assert CLIENT.get(API, params=params).content == before.content
    for code in ("000003", "000004"):
        data = CLIENT.get(API, params=dict(params, code=code)).json()
        assert data["periods"] == data["rows"] == data["timeline"] == []
    bad = CLIENT.get(API + "?code=000001&code=000003")
    assert bad.status_code == 422 and bad.json()["detail"]["parameter"] == "code"
    # 仅移除随机模式下的明细表，验证不完整升级不会拖垮其他接口。
    with conn.begin():
        conn.exec_driver_sql("DROP TABLE institutional_holding")
    missing = CLIENT.get(API)
    assert missing.status_code == 503 and missing.json() == {
        "detail": {"code": "holdings_unavailable", "parameter": None}}
    assert CLIENT.get("/api/v1/meta").status_code == 200
    for response in (before, bad, missing, empty):
        assert response.headers["Cache-Control"] == "private, no-store"


def test_concurrent(archive):
    """在读到通过决定后、读取持仓前由另一连接撤回，下一请求才显示撤回。"""
    from sqlalchemy import event

    conn, root = archive
    _, sample = pair(conn, root)
    fired = []

    def revoke(reader, cursor, statement, parameters, context, many):
        """只拦截首次读明细，在独立写连接提交，确认查询事务模式及前后结果。"""
        if not fired and "FROM institutional_holding" in statement:
            fired.append(True)
            assert reader.exec_driver_sql("SHOW transaction_read_only").scalar_one() == "on"
            assert reader.exec_driver_sql("SHOW transaction_isolation").scalar_one() == "repeatable read"
            decide(conn, sample, "revoke")

    event.listen(conn.engine, "before_cursor_execute", revoke)
    try:
        first = CLIENT.get(API, params=dict(asOf=AS_OF)).json()
        second = CLIENT.get(API, params=dict(asOf=AS_OF)).json()
    finally:
        event.remove(conn.engine, "before_cursor_execute", revoke)
    assert fired and first["rows"][1]["deltaShares"] == 500
    assert all(r["current"]["state"] == "revoke" and r["deltaShares"] is None for r in second["rows"])


def test_browser_samples(archive):
    """导出隔离 HTTP 响应供浏览器逐格复验，目录中仅含模拟公开字段。"""
    from pathlib import Path

    conn, root = archive
    pair(conn, root)
    report(conn, root, "510300", BASE, ["absent", "10"], source="mirror", mirror_check="模拟",
           version_confirmed=True, url="https://example.org/report?token=private")
    report(conn, root, CODE, "2023-12-31", ["80", "absent"])
    ident = freeze_pair(conn)
    target = Path("/tmp/etf061-contract")
    target.mkdir(exist_ok=True)
    for name, params in [("all", {}), ("one", dict(code=CODE)), ("empty", dict(periodEnd="2021-12-31")),
                         ("fixed", dict(code=CODE, snapshotId=ident)),
                         ("year", dict(code=CODE, compare="yearAgo")),
                         ("single", dict(code=CODE, institution="huijin_inv"))]:
        response = CLIENT.get(API, params=dict(asOf=AS_OF, **params))
        assert response.status_code == 200
        (target / (name + ".json")).write_bytes(response.content)


def test_preview(tmp_path, monkeypatch):
    """独立预览缺产物返回 503，构建后与其他预览入口共享静态文档。"""
    monkeypatch.setattr(main, "STATIC_DIR", tmp_path)
    assert CLIENT.get("/preview/holdings").status_code == 503
    (tmp_path / "home").mkdir()
    (tmp_path / "home" / "index.html").write_text("模拟入口")
    assert CLIENT.get("/preview/holdings").text == CLIENT.get("/preview/history").text == "模拟入口"


def fingerprint(conn):
    """读取四张归档表、冻结内容及全部模拟 PDF 的稳定摘要，回退演练前后不可改变。"""
    from hashlib import sha256
    from app.backfill.plan import digest
    from app.disclosure.evidence import archive_dir

    tables = ("institution", "disclosure_report", "disclosure_review", "institutional_holding",
              "history_snapshot", "source_observation")
    rows = {}
    for table in tables:
        # 表名只取上面的固定集合，按完整行排序，避免物理顺序变化引起误报。
        rows[table] = conn.exec_driver_sql(
            f"SELECT to_jsonb(t)::text AS body FROM {table} t ORDER BY body").scalars().all()
    rows["files"] = [(p.name, sha256(p.read_bytes()).hexdigest()) for p in sorted(archive_dir().glob("*.pdf"))]
    conn.rollback()
    return digest(rows)


@pytest.mark.parametrize("size", [2, 23])
def test_cost_and_rollback(archive, monkeypatch, size):
    """记录首轮与复查的 HTTP 成本，比较不同代码数，模拟撤去两个入口后旧站独立运行。

    计入设置只读事务的 SQL。两家机构共用的原件每轮只能读一次，不能靠跨请求
    缓存获得更快的复查成绩。首轮不强制清空操作系统缓存，耗时只作本机基线。
    """
    from pathlib import Path
    from time import perf_counter
    from sqlalchemy import event

    conn, root = archive
    for number in range(1, size + 1):
        pair(conn, root, f"{number:06d}")
    freeze_pair(conn)
    before = fingerprint(conn)
    # 老看板每次请求均写入服务器当前秒数。固定该时钟，保留对全部响应字节的核对。
    from unittest.mock import Mock
    clock = main.queries.datetime
    fixed = Mock(wraps=clock)
    fixed.now.return_value = clock.now()
    monkeypatch.setattr(main.queries, "datetime", fixed)
    legacy = ["/", "/legacy", "/api/v1/meta", "/api/v2/snapshots", "/preview/history"]
    original = [CLIENT.get(path).content for path in legacy]
    statements, files = [], []
    read_bytes = Path.read_bytes

    def record_sql(connection, cursor, statement, parameters, context, many):
        """只记录查询次数，避免把连接参数或证据值写入性能记录。"""
        statements.append(statement.split()[0])

    def record_read(path):
        """统计实际 PDF 字节读取，保留原有摘要检查和异常语义。"""
        if path.suffix == ".pdf":
            files.append(path.stem)
        return read_bytes(path)

    # 计数窗口只包围 HTTP 请求，归档造数和摘要比较不会混入结果。
    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_bytes", record_read)
        event.listen(conn.engine, "before_cursor_execute", record_sql)
        try:
            for phase in ("first", "repeat"):
                statements.clear()
                files.clear()
                start = perf_counter()
                response = CLIENT.get(API, params=dict(asOf=AS_OF))
                elapsed = (perf_counter() - start) * 1000
                print(size * 2, phase, len(statements), len(files), len(response.content), round(elapsed, 2))
                assert response.json()["summary"]["comparable"] == size * 2
                assert len(statements) == 5 and len(files) == len(set(files)) == size * 2
            files.clear()
            assert CLIENT.get(API, params=dict(asOf=AS_OF, code=CODE)).status_code == 200
            assert len(files) == len(set(files)) == 2
        finally:
            event.remove(conn.engine, "before_cursor_execute", record_sql)

    # 不回退迁移，进程中临时移除新入口，退出夹具会恢复路由表。
    router = main.app.router
    disabled = {API, "/preview/holdings"}
    monkeypatch.setattr(router, "routes", [r for r in router.routes if getattr(r, "path", None) not in disabled])
    assert all(CLIENT.get(path).status_code == 404 for path in disabled)
    assert [CLIENT.get(path).content for path in legacy] == original
    assert fingerprint(conn) == before


def test_corrected_evidence(archive):
    """4 月 15 日更正前后对照 HTTP 原文，未核不得显示旧值，可缺省排名与比例。"""
    conn, root = archive
    original, _ = pair(conn, root)
    params = dict(asOf="2025-04-14", code=CODE, institution="huijin_inv")
    before = CLIENT.get(API, params=params)
    changed = report(conn, root, CODE, BASE, ["12000", "38.5"], approved=False,
                     announced="2025-04-15", published="2025-04-15T01:30:00Z", notice="NEW",
                     corrects=original["form"]["report_id"], correction_reason="内部说明")
    assert CLIENT.get(API, params=params).content == before.content
    params["asOf"] = "2025-04-15"
    current = CLIENT.get(API, params=params).json()["rows"][0]["current"]
    assert current["state"] == "pending" and current["evidence"]["correction"]
    assert all(current[key] is None for key in ("shares", "rank", "percent"))
    # 明确缺少可选字段也允许签认，禁止填零或暴露私有注记。
    changed["form"]["rows"][0].update(rank=None, percent=None, note="非公开备注")
    decide(conn, changed, "approve")
    response = CLIENT.get(API, params=params)
    current = response.json()["rows"][0]["current"]
    assert current["shares"] == 12000 and current["rank"] is current["percent"] is None
    assert current["evidence"]["published"] == "2025-04-15T09:30:00+08:00"
    assert "非公开备注" not in response.text and "内部说明" not in response.text


def test_reference_boundaries(archive):
    """单一未来批次不提供值，冻结缺日和免测不借邻日，折算仅计入左开右闭区间。"""
    from app.api.holdings_reference import references

    conn, root = archive
    pair(conn, root)
    freeze_pair(conn, "2025-09-02T00:00:00+08:00")
    data = lookup(conn)
    assert data["snapshot"] is None and data["rows"][0]["current"]["fundState"] == "no_batch"
    conn.rollback()
    ident = freeze_pair(conn)

    def change_batch(day, exempt=False):
        """在本用例未提交事务内构造仅基期有值的不同事件边界，退出时自动回滚。"""
        from app.quality import encode
        payload = conn.exec_driver_sql("SELECT payload FROM history_snapshot WHERE digest=%s", (ident,)).scalar_one()
        payload["events"][0]["day"] = day
        payload["values"] = payload["values"][:1]
        if exempt:
            payload["plan"]["facts"] = [dict(kind="suspension", code=CODE, visible=END,
                                              start=END, value="份额")]
        conn.exec_driver_sql("UPDATE history_snapshot SET payload=%s WHERE digest=%s", (encode(payload), ident))
        return references(conn, dict(snapshotId=ident, asOf=AS_OF), h.cutoff(AS_OF), [CODE], BASE, END)

    _, values, codes = change_batch(BASE)
    assert not codes and values[CODE, END][0] == "missing" and values[CODE, BASE][1] == 1000000
    _, values, codes = change_batch(END, exempt=True)
    assert codes == {CODE} and values[CODE, END][0] == "exempt"

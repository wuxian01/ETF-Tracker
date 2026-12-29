"""跨期回看的独立样本。仅写入测试夹具分配的目录和 schema。"""
from hashlib import sha256
from pathlib import Path

from pypdf import PdfWriter

from app import store
from app.disclosure.archive import stage
from app.disclosure.review import review
from tests.disclosure_samples import samples

CODE = "000001"
BASE = "2024-12-31"
END = "2025-06-30"
AS_OF = "2025-09-01"


def report(conn, root: Path, code, end, values, *, approved=True, **changes):
    """通过归档命令的写入路径生成一个可独立撤回的版本，返回报告和决定编号。

    values 顺序为汇金投资、汇金资管。字符串表示份，二元组可指定万份。
    absent、no_table 是有证据的未披露，不能代替缺报。每个版本有独立原件。
    """
    manifest, forms = samples(root)
    year = int(end[:4])
    annual = end.endswith("12-31")
    announced = f"{year+1}-03-30" if annual else f"{year}-08-30"
    notice = f"N{code}{end.replace('-', '')}"
    item = dict(manifest["reports"][0], code=code, kind="annual" if annual else "interim",
                start=f"{year}-01-01", end=end, announced=announced, notice=notice,
                url=f"https://www.sse.com.cn/disclosure/{notice}.pdf")
    item.update(changes)
    # 测试独立摘要和同公告异文，不能靠相同的空白 PDF 冒充多个版本。
    index = len(list(root.glob("case-*.pdf")))
    path = root / f"case-{index}.pdf"
    pdf = PdfWriter()
    pdf.add_metadata({"/Title": path.stem})
    for _ in range(2):
        pdf.add_blank_page(width=300, height=500)
    pdf.write(path)
    item.update(file=path.name, sha256=sha256(path.read_bytes()).hexdigest())
    # 复核表与生成文件分开构造，缺口状态不得残留模板中的数量或比例。
    form = forms[0]
    for row, value in zip(form["rows"], values, strict=True):
        if value in ("absent", "no_table"):
            key = row["institution"]
            row.clear()
            row.update(institution=key, section="模拟持有人", first=1, last=2, state=value, note="私有备注")
        else:
            row["quantity"], row["unit"] = value if isinstance(value, tuple) else (value, "份")
            if row["quantity"] == "0":
                row["percent"] = "0"
    # 测试使用与 CLI 相同的会话锁，确保先登记文件，后写入整份复核结果。
    with store.collection_lock(conn) as locked:
        assert locked
        with conn.begin():
            conn.exec_driver_sql("""INSERT INTO instrument(code,name,market,updated_at)
                VALUES (%s,'样本','SH',now()) ON CONFLICT DO NOTHING""", (code,))
        result = stage(dict(manifest, reports=[item]), root, conn)
        assert result["failed"] == 0, result
        form["report_id"] = result["results"][0]["report_id"]
        decision = review(conn, form)["review_id"] if approved else None
    return dict(form=form, decision=decision, item=item)


def pair(conn, root, code=CODE):
    """构造跨年列名，基期 1.2500 万份到本期 13000 份，另一机构从 38.5 份到明列零。"""
    return (report(conn, root, code, BASE, [("1.2500", "万份"), "38.5"]),
            report(conn, root, code, END, ["13000", "0"]))


def decide(conn, sample, action):
    """为测试版本追加决定，保留前序编号以模拟同一原件先纠错再撤回。"""
    form = dict(sample["form"], previous=sample["decision"], action=action)
    if action != "approve":
        form["rows"] = []
    with store.collection_lock(conn) as locked:
        assert locked
        sample["decision"] = review(conn, form)["review_id"]


def freeze_pair(conn, created="2025-08-31T09:00:00+08:00", *, start=BASE, closed=False,
                event="2025-01-01", issues=None, sample=False, scope="基金全体"):
    """写入测试用冻结快照及对应两条交易所观测，返回显式批次摘要。

    日期和份额独立固定。两期分别为 100、110 万份。可单独改变范围、
    公告日、样本范围和开市状态，用于验证不能拼接批次或借用邻日。
    """
    from decimal import Decimal
    from app import quality
    from app.backfill.plan import digest

    axis = {BASE: "closed" if closed else "open", END: "open"}
    plan = dict(method="v2", pool=[dict(code=CODE, market="SH", listed_date="2020-01-01")], facts=[],
                full_codes=[CODE, "510300"] if sample else [CODE], start=start, end=END,
                calendar={"SH": axis}, calendar_base={"SH": axis})
    key = digest(plan)
    values = []
    with conn.begin():
        conn.exec_driver_sql("""INSERT INTO history_plan(id,definition,baseline) VALUES (%s,%s,'{}')
            ON CONFLICT DO NOTHING""", (key, quality.encode(plan)))
        # 明确口径是合成证据的一部分，不能仅因交易所字段是份额就假设全体。
        for day, raw_value, shares in [(BASE, "100.00", "1000000"), (END, "110.00", "1100000")]:
            raw = dict(SEC_CODE=CODE, STAT_DATE=day, TOT_VOL=raw_value, 份额口径=scope)
            batch = digest([created, key, issues, event])
            quality.save(conn, CODE, "份额", day, "sse", batch, day, raw, "万份",
                         value=Decimal(shares), fetched=created)
            values.append(dict(code=CODE, day=day, kind="份额", value=shares, batch=batch, digest=digest(raw)))
        # 末端聚合后再取摘要，事件公告日不同的快照不能复用同一标识。
        events = [dict(code=CODE, day="2025-05-01", announced=event, status="pending", ratio="2")]
        payload = dict(plan=plan, values=values, issues=issues or [], events=events)
        ident = digest(payload)
        conn.exec_driver_sql("""INSERT INTO history_snapshot(digest,plan,payload,created_at)
            VALUES (%s,%s,%s,%s)""", (ident, key, quality.encode(payload), created))
    return ident

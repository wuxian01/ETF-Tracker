"""按指定档案和完整的版本关系核对，不以查询子集掩盖冲突。"""
import re

from app import store
from .evidence import Invalid, check_manifest, metadata, orphans, verify_copy


def versions(conn):
    """读取各版本最后一次决定，返回编号映射和有冲突的版本编号集合。

    已明确排除的误件保留复核历史，但不再参与判定。其余同期版本必须
    构成一条有明确前序的链。两个独立根、同公告异文、断链和分叉都需人工澄清。
    """
    records = store.query(conn, """SELECT r.*, d.id AS review_id, d.action, d.reviewed_at
        FROM disclosure_report r LEFT JOIN LATERAL (
            SELECT id,action,reviewed_at FROM disclosure_review
            WHERE report_id=r.id ORDER BY id DESC LIMIT 1
        ) d ON true ORDER BY r.id""").all()
    groups = {}
    for row in records:
        if row.action != "exclude":
            key = (row.code, row.kind, row.period_start, row.period_end)
            groups.setdefault(key, []).append(row)
    conflicts = set()
    for group in groups.values():
        # 前序报告在入库时已存在，沿用创建顺序检验链，绝不按下载时间猜测新旧。
        previous = None
        notices = set()
        for row in group:
            if row.corrects != previous or (row.platform, row.notice) in notices:
                conflicts.update(r.id for r in group)
                break
            previous = row.id
            notices.add((row.platform, row.notice))
    return {r.id: r for r in records}, conflicts


def selected(manifest, report_id, records):
    """按清单或单个编号定位报告，返回排序键、档案及匹配错误。

    用业务键加原件摘要匹配，下载链接和批号变化不新增核对项。
    缺件、无效元数据仍各占两项。错误时只输出经过格式检查的代码和期末。
    """
    if report_id is not None:
        report = records.get(report_id)
        if not report:
            raise Invalid("report_id")
        yield report.code, str(report.period_end), report, None
        return
    index = {(r.code, r.kind, r.period_start, r.period_end, r.digest): r for r in records.values()}
    seen = set()
    for raw in check_manifest(manifest)["reports"]:
        item = raw if isinstance(raw, dict) else {}
        code, end = str(item.get("code")), str(item.get("end"))
        code = code if re.fullmatch("[0-9]{6}", code) else ""
        end = end if re.fullmatch("[0-9]{4}-[0-9]{2}-[0-9]{2}", end) else ""
        try:
            data = metadata(item)
        except Invalid as exc:
            yield code, end, None, str(exc)
            continue
        key = tuple(data[k] for k in ("code", "kind", "period_start", "period_end", "digest"))
        report = index.get(key)
        if not report:
            yield code, end, None, "not_archived"
        elif any(report[k] != data[k] for k in ("announced", "published", "corrects")):
            yield code, end, report, "metadata_conflict"
        elif report.id not in seen:
            seen.add(report.id)
            yield code, end, report, None


def audit(conn, manifest=None, report_id=None):
    """只读重放一批档案或单份报告，逐机构输出证据状态和可核对的精确值。

    分母含缺件和未完成项。通过数表示已复核的结论数，包含明确未披露。
    仅在无冲突、原件完整且整份复核通过时展示数值，避免把过期行当作现状。
    """
    # 所有报告共用只读快照，避免先读决定、再读明细期间并发撤回造成混用。
    with conn.begin():
        conn.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        records, conflicts = versions(conn)
        holders = sorted(r.id for r in store.query(conn, "SELECT id FROM institution"))
        if holders != ["huijin_am", "huijin_inv"]:
            raise Invalid("institutions")
        items = []
        for code, end, report, error in selected(manifest, report_id, records):
            # 对已签认的报告也要重新核验文件。不能因之前通过就沿用旧结果。
            rows = {}
            if report and not error:
                try:
                    verify_copy(report.digest)
                except Invalid as exc:
                    error = str(exc)
                except OSError:
                    error = "file"
                if not error:
                    if report.id in conflicts:
                        error = "conflict"
                    elif report.action != "approve":
                        error = report.action or "pending"
                    else:
                        rows = {r.institution: r for r in store.query(conn, """
                            SELECT * FROM institutional_holding WHERE review_id=%s""", (report.review_id,))}
                        if sorted(rows) != holders:
                            error = "incomplete"
            for holder in holders:
                item = dict(code=code, end=end, report_id=report.id if report else None,
                            institution=holder, error=error, shares=None, percent=None, rank=None)
                if report:
                    item.update(digest=report.digest, announced=report.announced, published=report.published,
                                corrects=report.corrects, review_id=report.review_id, source=report.source,
                                precision="time" if report.published else "date", reviewed_at=report.reviewed_at)
                if not error:
                    row = rows[holder]
                    item.update(state=row.state, first=row.first_page, last=row.last_page,
                                shares=row.shares, percent=row.percent, rank=row.rank)
                items.append(item)
        unused = orphans({r.digest for r in records.values()})
    # 排序时以零代替未匹配编号，不改变实际输出的空值。
    items.sort(key=lambda r: (r["code"], r["end"], r["report_id"] or 0, r["institution"]))
    failed = sum(bool(row["error"]) for row in items)
    return dict(expected=len(items), passed=len(items)-failed, failed=failed, items=items, orphans=unused)

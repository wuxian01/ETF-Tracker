"""本地报告导入。入库只登记完整可验证的原件，失败项由输入清单持续跟踪。"""
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app import store
from .evidence import Invalid, check_manifest, inspect_source, orphans, persist


def register(conn, data):
    """在调用方的单份事务中登记已落盘的文件，返回稳定的报告编号。

    同份报告换了下载链接或批号仍复用已有档案。不能把报告期、公告日期或
    更正关系的矛盾当作重试，否则复核时将读到与导入清单不一致的日期。
    """
    existing = store.query(conn, """SELECT * FROM disclosure_report
        WHERE code=%s AND kind=%s AND period_start=%s AND period_end=%s AND digest=%s""",
        tuple(data[k] for k in ("code", "kind", "period_start", "period_end", "digest"))).first()
    if existing:
        if any(existing[k] != data[k] for k in ("announced", "published", "corrects")):
            raise Invalid("metadata_conflict")
        return existing.id
    # 更正必须有独立公告和本组的前序原件，不能把跨基金或跨期版本串起来。
    if data["corrects"] is not None:
        parent = store.query(conn, "SELECT * FROM disclosure_report WHERE id=%s",
                             (data["corrects"],)).first()
        if (not parent or any(parent[k] != data[k] for k in ("code", "kind", "period_start", "period_end"))
                or (parent.platform, parent.notice) == (data["platform"], data["notice"])
                or parent.announced > data["announced"]
                or (parent.published and data["published"] and parent.published > data["published"])):
            raise Invalid("corrects")
    # 明确列名，不让清单中的自由字段进入 SQL 结构。
    return conn.execute(text("""INSERT INTO disclosure_report
        (code,kind,period_start,period_end,platform,notice,title,batch,announced,published,
         acquired,directory,url,source,mirror_check,digest,pages,corrects,correction_reason)
        VALUES (:code,:kind,:period_start,:period_end,:platform,:notice,:title,:batch,
                :announced,:published,:acquired,:directory,:url,:source,:mirror_check,
                :digest,:pages,:corrects,:correction_reason) RETURNING id"""), data).scalar_one()


def stage(manifest, root, conn=None):
    """逐份试算或登记清单，返回序号、业务键、摘要和失败数。

    conn 为空时只读原件。正式导入要求调用方持有作业锁，文件验证在事务外完成。
    单份失败后继续处理其余报告，连接丢失时会话锁也丢失，必须终止作业。
    """
    results = []
    for index, item in enumerate(check_manifest(manifest)["reports"], 1):
        try:
            data, content = inspect_source(item, root)
            row = dict(index=index, **{k: data[k] for k in (
                "code", "kind", "period_end", "announced", "published", "digest", "pages")})
            if conn is not None:
                persist(content, data["digest"])
                with conn.begin():
                    row["report_id"] = register(conn, dict(data, batch=manifest["batch"]))
            results.append(row)
        except (Invalid, OSError, SQLAlchemyError) as exc:
            if conn is not None and conn.invalidated:
                raise
            category = "file" if isinstance(exc, OSError) else "storage"
            results.append(dict(index=index, error=str(exc) if isinstance(exc, Invalid) else category))
    # 缺外键等情况可能留下完整 PDF，报告无引用摘要而不删文件。
    unused = [] if conn is None else orphans({
        r.digest for r in store.query(conn, "SELECT digest FROM disclosure_report")})
    return dict(results=results, failed=sum("error" in row for row in results), orphans=unused)

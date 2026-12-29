"""把各机构的人工核对结果转换为可审计的持仓明细。"""
from decimal import Decimal
from hashlib import sha256
import json
import re

from sqlalchemy import text

from app import store
from .evidence import Invalid, required, verify_copy

# 指数表示小数点右移位数，避免依赖当前 Decimal 上下文的默认有效位数。
UNITS = {"份": 0, "万份": 4, "亿份": 8}


def number(row, key, shift=0):
    """读取非负十进制原文，精确换算为份或百分数值。

    原文 1.2500 万份等于 12500 份，百分比 42.62 不移动小数点。
    只接收十进制字符串，拒绝浮点近似、科学计数、非有限值和错位千分符。
    """
    raw = required(row, key)
    if not re.fullmatch(r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?", raw):
        raise Invalid(key)
    return Decimal(raw.replace(",", "") + f"E{shift}")


def detail(row, holders, pages):
    """校验一行人工识别结果，返回可绑定到持仓表的字段。

    holders 来自机构档案，pages 是原件实际页数。跨页定位包含首尾页。
    未披露只保留证据，不允许带入旧值。列名但比例缺失时须单独说明原因。
    """
    key = required(row, "institution")
    if key not in holders:
        raise Invalid("institution")
    first, last = row.get("first"), row.get("last")
    if type(first) is not int or type(last) is not int or not 1 <= first <= last <= pages:
        raise Invalid("pages")
    state = required(row, "state")
    item = dict(institution=key, state=state, first_page=first, last_page=last,
                section=required(row, "section"), name=None, rank=None, quantity=None,
                unit=None, shares=None, percent=None, basis=None, note=None)
    # 明确拒绝输入换算后的数值，只允许从数量原文派生，防止误把份当作万份。
    if set(row) - {"institution", "first", "last", "section", "state", "name", "rank",
                   "quantity", "unit", "percent", "basis", "note"}:
        raise Invalid("fields")
    if state in ("absent", "no_table"):
        if any(row.get(k) is not None for k in ("name", "rank", "quantity", "unit", "percent", "basis")):
            raise Invalid("unexpected_value")
        return dict(item, note=required(row, "note"))
    if state != "listed":
        raise Invalid("state")

    # 只消除排版空白，名称含义不同或同名重复均不能合并。
    name = required(row, "name")
    if "".join(name.split()) != holders[key]:
        raise Invalid("name")
    rank = row.get("rank")
    if rank is not None and (type(rank) is not int or not 1 <= rank <= 10):
        raise Invalid("rank")
    unit = required(row, "unit")
    if unit not in UNITS:
        raise Invalid("unit")
    item.update(name=name, rank=rank, quantity=required(row, "quantity"), unit=unit,
                shares=number(row, "quantity", UNITS[unit]))
    if row.get("percent") is None:
        item["note"] = required(row, "note")
    else:
        percent = number(row, "percent")
        if percent > 100:
            raise Invalid("percent")
        item.update(percent=percent, basis=required(row, "basis"))
    return item


def details(rows, holders, pages):
    """按报告整体验证两家机构，防止半份复核、重复机构或同一张表既存在又缺失。"""
    # 即使机构档案被误删，空表也绝不能把半份或空白复核单判为完整。
    if set(holders) != {"huijin_inv", "huijin_am"}:
        raise Invalid("institutions")
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise Invalid("rows")
    result = [detail(row, holders, pages) for row in rows]
    if len(result) != len(holders) or {r["institution"] for r in result} != set(holders):
        raise Invalid("institutions")
    states = {r["state"] for r in result}
    if "no_table" in states and len(states) > 1:
        raise Invalid("table")
    return result


def review(conn, form):
    """在作业锁内追加一份复核决定，返回决定编号和动作。

    表单必须明确 previous，首次为 null。决定与两家机构的结论同一事务提交，
    缺项、旧版本或原件异常时均不留下部分明细。原样重放返回原编号，
    不能把过期的通过决定重新设为当前结果。
    """
    if not isinstance(form, dict) or type(form.get("report_id")) is not int:
        raise Invalid("report_id")
    # 不接收未归档的额外字段，避免复核人以为补充说明已写入而实际丢失。
    if set(form) - {"report_id", "previous", "reviewer", "reason", "action", "rows"}:
        raise Invalid("fields")
    previous = form.get("previous")
    if "previous" not in form or (previous is not None and type(previous) is not int):
        raise Invalid("previous")
    reviewer, reason = required(form, "reviewer"), required(form, "reason")
    action = required(form, "action")
    if action not in ("approve", "return", "revoke", "exclude"):
        raise Invalid("action")
    if action != "approve" and form.get("rows"):
        raise Invalid("rows")
    digest = sha256(json.dumps(form, sort_keys=True, allow_nan=False).encode()).hexdigest()
    with conn.begin():
        # 先锁住版本再检查前序，防止两个复核人基于同一份旧决定同时提交。
        report = store.query(conn, "SELECT * FROM disclosure_report WHERE id=%s FOR UPDATE",
                             (form["report_id"],)).first()
        if not report:
            raise Invalid("report_id")
        history = store.query(conn, """SELECT id,digest FROM disclosure_review
            WHERE report_id=%s ORDER BY id DESC""", (report.id,)).all()
        for old in history:
            if old.digest == digest:
                return dict(review_id=old.id, action=action, replay=True)
        if previous != (history[0].id if history else None):
            raise Invalid("previous")

        # 失去原件仍允许撤回或排除误件，唯有通过时必须再次核实原件。
        rows = []
        if action == "approve":
            verify_copy(report.digest)
            holders = {r.id: r.name for r in store.query(conn, "SELECT * FROM institution")}
            rows = details(form.get("rows"), holders, report.pages)
        decision = store.query(conn, """INSERT INTO disclosure_review
            (report_id,previous,reviewer,reason,action,digest) VALUES (%s,%s,%s,%s,%s,%s)
            RETURNING id""", (report.id, previous, reviewer, reason, action, digest)).one()
        if rows:
            conn.execute(text("""INSERT INTO institutional_holding
                (review_id,institution,state,section,first_page,last_page,name,rank,quantity,unit,
                 shares,percent,basis,note) VALUES (:review_id,:institution,:state,:section,
                 :first_page,:last_page,:name,:rank,:quantity,:unit,:shares,:percent,:basis,:note)"""),
                [dict(row, review_id=decision.id) for row in rows])
    return dict(review_id=decision.id, action=action, replay=False)

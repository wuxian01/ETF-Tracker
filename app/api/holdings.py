"""按上海已结束自然日回看公开报告。复核质量采用当前状态。"""
import json
import re
from datetime import date, datetime, timedelta
from decimal import Decimal, localcontext

from app import config, store
from app.disclosure import evidence
from .detail_queries import parameters
from .holdings_reference import references
from .statistics import fail, iso

FIELDS = {"asOf", "periodEnd", "compare", "code", "institution", "snapshotId"}


def filters(params, today=None):
    """校验档案筛选，返回规范日期字符串和保留前导零的代码。

    today 只供边界测试注入上海日期。默认昨天，即使是周末也不能移到上个
    交易日。只接受完整半年期末，非法或重复字段沿用 v2 的 422 错误结构。
    """
    parameters(params, FIELDS)
    yesterday = (today or datetime.now(store.SHANGHAI).date()) - timedelta(days=1)
    day = iso(params.get("asOf", yesterday.isoformat()), "asOf", yesterday)
    period = params.get("periodEnd")
    if period is not None:
        iso(period, "periodEnd", date.fromisoformat(day))
        if period[5:] not in ("06-30", "12-31"):
            fail("periodEnd")
    # 可见性由报告决定。不能按今日观察池拒绝已退出的代码。
    if "code" in params and not re.fullmatch("[0-9]{6}", params["code"]):
        fail("code")
    if "institution" in params and params["institution"] not in config.HOLDERS:
        fail("institution")
    if params.get("compare", "previous") not in ("previous", "yearAgo"):
        fail("compare")
    if "snapshotId" in params and not re.fullmatch("[0-9a-f]{64}", params["snapshotId"]):
        fail("snapshotId")
    return dict(asOf=day, periodEnd=period, code=params.get("code"),
                institution=params.get("institution"), compare=params.get("compare", "previous"),
                snapshotId=params.get("snapshotId"))


def exact(key, value):
    """同一份数或原表百分数提供数字和精确文本，空值两列均为 null，零保留为零。"""
    return {key: value, key + "Text": format(value, "f") if value is not None else None}


def encode(value):
    """序列化本接口的 JSON 树，Decimal 直接写十进制数字，避免中途转浮点丢精度。

    容器仅由服务端构造，键和值中的字符串均交由标准库转义。仅有限 Decimal
    可作为数字输出，例如 9007199254740993.01 的原始数字与附带文本必须一致。
    """
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("非有限值")
        return format(value, "f")
    if isinstance(value, dict):
        return "{" + ",".join(json.dumps(k) + ":" + encode(v) for k, v in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ",".join(encode(v) for v in value) + "]"
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def cutoff(day):
    """把上海截止日换成不含端点的次日零点，日精度公告在本日结束时可见。"""
    return datetime.fromisoformat(day).replace(tzinfo=store.SHANGHAI) + timedelta(days=1)


def visible(conn, day, code=None):
    """在调用方只读事务中批量取可见版本与当前签认的明细，返回按代码和期末分组的档案。

    SQL 先限定公开范围。后录入的人工转录纠错可以作用于旧报告，未来更正
    公告却不能提前改变选项或造成冲突。查询与观察池及当前是否持有无关。
    """
    # 只按公告建立可见集合。复核编号仅用于选同一报告内的最后决定。
    groups, decisions = {}, {}
    reports = conn.exec_driver_sql("""
        SELECT r.id,r.code,r.kind,r.period_start,r.period_end,r.announced,r.published,
               r.platform,r.notice,r.source,r.url,r.digest,r.corrects,r.pages,
               d.id AS decision,d.action
        FROM disclosure_report r
        LEFT JOIN LATERAL (SELECT id, action FROM disclosure_review
            WHERE report_id=r.id ORDER BY id DESC LIMIT 1) d ON true
        WHERE r.announced<=%s AND (r.published IS NULL OR r.published<%s)
          AND (%s::text IS NULL OR r.code=%s) AND d.action IS DISTINCT FROM 'exclude'
        ORDER BY r.code,r.period_end,r.id""", (day, cutoff(day), code, code)).mappings()
    for row in reports:
        report = dict(row, entries={})
        groups.setdefault((row.code, row.period_end.isoformat()), []).append(report)
        if row.action == "approve":
            decisions[row.decision] = report["entries"]

    # 一并读取两家结论，即使只查一家也要检查整份签认。空集合仍检查表结构。
    for item in conn.exec_driver_sql("""SELECT review_id,institution,state,first_page,last_page,
            section,rank,shares,percent,basis,i.name AS identity_name FROM institutional_holding h
            JOIN institution i ON i.id=h.institution
            WHERE review_id=ANY(%s::bigint[])""", (list(decisions),)).mappings():
        decisions[item.review_id][item.institution] = item
    return groups


def resolve(versions):
    """按更正关系找唯一末端，返回整份报告的状态及可定位版本，缺报或冲突无版本。

    只消费已公开且未排除的版本。发布日期相同也可以按明确的更正关系选择，
    误件排除导致断链时继续标记冲突，不能用下载时间或最大编号代替更正依据。
    """
    if not versions:
        return "missing", None
    successors, notices = {}, set()
    for row in versions:
        notice = row["platform"], row["notice"]
        if (row["corrects"] in successors or notice in notices or
                any(row[k] != versions[0][k] for k in ("period_start", "kind"))):
            return "conflict", None
        successors[row["corrects"]] = row
        notices.add(notice)
    # 从唯一根向后消耗全部节点，剩余节点意味着断链或环。
    tail = successors.pop(None, None)
    while tail and tail["id"] in successors:
        tail = successors.pop(tail["id"])
    if not tail or successors:
        return "conflict", None

    if tail["action"] != "approve":
        return tail["action"] or "pending", tail
    # 保持与归档签认一致。一张表不可能对一家为无表，对另一家却有原文。
    entries = tail["entries"]
    states = {item.state for item in entries.values()}
    if (set(entries) != set(config.HOLDERS) or ("no_table" in states and len(states) > 1)
            or any(item.last_page > tail["pages"] or item.identity_name != config.HOLDERS[key]
                   for key, item in entries.items())):
        return "incomplete", tail
    return "approved", tail


def public_link(url):
    """只允许交易所公开目录中的静态 PDF，其他来源靠公告编号定位，不请求外部网络。

    对整串地址作正向匹配，避免凭据、查询签名、编码路径和相似域名被带入页面。
    """
    pattern = (r"https://(?:www\.sse\.com\.cn/disclosure|www\.szse\.cn/disclosure|"
               r"disc\.static\.szse\.cn/download)(?:/[a-zA-Z0-9_-]+)+\.[pP][dD][fF]")
    return url if re.fullmatch(pattern, url) else None


def file_status(digest):
    """验证本地摘要，区分整个目录不可用、单份失踪和原件变化，绝不返回文件路径。"""
    try:
        if not evidence.archive_dir().is_dir():
            return "archive_unavailable"
        evidence.verify_copy(digest)
    except evidence.Invalid as exc:
        return {"missing": "file_missing", "sha256": "file_changed"}.get(str(exc), "archive_unavailable")
    except OSError:
        return "archive_unavailable"
    return "approved"


def endpoint(versions, day, institution, checked):
    """构造单一机构在指定期末的公开证据卡，checked 仅在本次查询中按摘要去重。

    未通过整份核验时只保留公开的版本定位，隐藏份额、名次和人工转录字段。
    例如更正件缺页不可拿原版的持仓数字配上新版的公告编号。
    """
    state, row = resolve(versions)
    result = dict(periodEnd=day, evidence=None, rank=None, basis=None,
                  **exact("shares", None), **exact("percent", None))
    # 仅投影公开定位，不转发内部决定、自由文本理由和文件路径。
    if row:
        published = row["published"]
        result["evidence"] = dict(
            start=row["period_start"].isoformat(), announced=row["announced"].isoformat(),
            published=published.astimezone(store.SHANGHAI).isoformat() if published else None,
            precision="time" if published else "date", correction=row["corrects"] is not None,
            source=row["source"], platform=row["platform"], notice=row["notice"],
            digest=row["digest"], url=public_link(row["url"]))
    if state == "approved":
        # 校验必须在通过复核之后，防止整批挂载失效时掩盖明确的撤回状态。
        key = row["digest"]
        if key not in checked:
            checked[key] = file_status(key)
        state = checked[key]
    if state == "approved":
        item = row["entries"][institution]
        state = item.state
        result["evidence"].update(first=item.first_page, last=item.last_page, section=item.section)
        result.update(rank=item.rank, basis=item.basis, **exact("shares", item.shares),
                      **exact("percent", item.percent))
    return dict(result, state=state)


def previous(day, year_ago=False):
    """按自然半年期倒推，六月末上期为上一年年末，缺报也不跳到有数据的年份。"""
    year = int(day[:4])
    if year_ago:
        return f"{year - 1:04d}{day[4:]}"
    if day.endswith("06-30"):
        return f"{year - 1:04d}-12-31"
    return f"{year:04d}-06-30"


def query(conn, params):
    """为整张对照表一次选定两期，单只查询另外保留六个自然期末的显式缺口。

    先在可见范围内限定代码，再求两个端点的并集。只有基期报告的基金也要
    显示本期缺报。无档案时保留用户选择，不从静态标签制造持仓行。
    """
    selected = filters(params)
    code = selected["code"]
    groups = visible(conn, selected["asOf"], code)
    periods = sorted({day for _, day in groups}, reverse=True)
    end = selected["periodEnd"] or next(iter(periods), None)
    selected["periodEnd"] = end
    base = previous(end, selected["compare"] == "yearAgo") if end else None
    codes = sorted({key for key, day in groups if day in (base, end)})
    holders = [selected["institution"]] if selected["institution"] else sorted(config.HOLDERS)
    # 同一原件可能同时用于两家机构、表格和轨迹，共用请求内校验结果。
    checked, rows, timeline = {}, [], []
    for key in codes:
        for holder in holders:
            rows.append(dict(code=key, institution=holder, name=config.HOLDERS[holder],
                             current=endpoint(groups.get((key, end)), end, holder, checked),
                             base=endpoint(groups.get((key, base)), base, holder, checked)))

    # 时间线始终按半年展开，即便表格选择上年同期，轨迹中仍保留中间一期。
    if code and periods and end:
        axis = [end]
        for _ in range(5):
            axis.append(previous(axis[-1]))
        for holder in holders:
            points = [endpoint(groups.get((code, day)), day, holder, checked) for day in reversed(axis)]
            timeline.append(dict(institution=holder, name=config.HOLDERS[holder], points=points))
    # 先用机构原表计算差额，再添加独立参考值。休市与缺批次不抹去已算结果。
    summary = compare_rows(rows)
    batch, funds, risks = references(conn, selected, cutoff(selected["asOf"]), codes, base, end)
    for row in rows:
        row["conversion"] = "risk" if row["code"] in risks else "unverified"
        for side in ("current", "base"):
            item = row[side]
            state, shares, source = funds[row["code"], item["periodEnd"]]
            item.update(fundState=state, fundSource=source, **exact("fundShares", shares))
    return dict(snapshot=batch, summary=summary, filters=selected, periods=periods, baseEnd=base, rows=rows, timeline=timeline,
                units=dict(shares="份", percent="%"))


def compare_rows(rows):
    """给每个代码与机构组合补充原表差及两端原因，返回以这些组合为分母的计数。

    明列零可参与减法，缺报和已核未披露则分别计数。12500 份变成未列名时
    差额为空，不能解释为减少 12500 份。结果不合计不同基金的份额。
    """
    counts = dict(total=len(rows), listed=0, undisclosed=0, unavailable=0, comparable=0)
    for row in rows:
        state = row["current"]["state"]
        if state == "listed":
            counts["listed"] += 1
        elif state in ("absent", "no_table"):
            counts["undisclosed"] += 1
        else:
            counts["unavailable"] += 1
        reasons = {side: row[side]["state"] for side in ("base", "current")
                   if row[side]["state"] != "listed"}
        delta = None
        if not reasons:
            # 覆盖整数和小数对齐后的全部有效位，不能依赖默认的 28 位精度。
            left, right = row["current"]["shares"], row["base"]["shares"]
            with localcontext() as ctx:
                ctx.prec = max(left.adjusted(), right.adjusted(), 0) + 2 - min(
                    left.as_tuple().exponent, right.as_tuple().exponent, 0)
                delta = left - right
            counts["comparable"] += 1
        row.update(reasons=reasons, **exact("deltaShares", delta))
    return counts

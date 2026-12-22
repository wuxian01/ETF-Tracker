"""按候选来源解析，区分接口成功、目标出现和字段可用。"""
import re
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from .plan import ANCHORS, DAYS, D, NEXT, PREVIOUS, T

LISTED = {"510300": "2012-05-28", "510050": "2005-02-23",
          "159919": "2012-05-28", "159915": "2011-12-09"}
# 此处只有本次已核实的离散日期，不能用工作日推断历史覆盖。
OPEN = {*ANCHORS, *DAYS, PREVIOUS, D, NEXT}
# 固定窗口已逐日对照交易所休市公告和 dec21_recent/1 的 125 个交易日。
CLOSED = {"2026-09-25", *(f"2026-10-{i:02}" for i in range(1, 8))}
DATES = [date(2026, 6, 21) + timedelta(days=i) for i in range(184)]
SPAN_DAYS = tuple(str(d) for d in DATES if d.weekday() < 5 and str(d) not in CLOSED)
OPEN.update(SPAN_DAYS)
OPEN.update(LISTED.values())
SCHEMA = {
    "hx": ("净值", "净值日期", ["单位净值"]),
    "js": ("净值", "日期", ["份额净值"]),
    "sse": ("份额", "STAT_DATE", ["TOT_VOL"]),
    "szse": ("份额", "日期", ["基金规模(份)"]),
    "cs": ("指数", "日期", ["收盘"]),
    "cni": ("指数", "日期", ["收盘价"]),
    "sh": ("份额", "统计日期", ["基金份额"]),
    "sz": ("份额", "日期", ["基金份额"]),
    "snapshot": ("份额", None, ["基金份额"]),
    "nav": ("净值", "净值日期", ["单位净值"]),
    "ths": ("净值", "最新-交易日", ["最新-单位净值"]),
    "sina": ("日线", "date", "open high low close volume amount".split()),
    "em": ("日线", "日期", "开盘 最高 最低 收盘 成交量 成交额".split()),
    "index": ("指数", "日期", ["收盘"]),
}
STANDARD = {"日线": ["开", "高", "低", "收", "手", "元"], "份额": ["份"],
            "净值": ["元/份"], "指数": ["点"]}


def symbol(value):
    """恢复六位代码，拒绝错误市场前缀或非代码文本。"""
    match = re.fullmatch(r"(sh|sz)?(\d{1,6})(?:\.0)?", str(value).strip().lower())
    if not match:
        return None
    prefix, digits = match.groups()
    code = digits.zfill(6)
    expected = "sz" if code.startswith(("1", "3")) else "sh"
    return code if not prefix or prefix == expected else None


def iso(value):
    """仅采用原表日期，拒绝空值和无效日期。"""
    try:
        return date.fromisoformat(str(value)[:10]).isoformat()
    except ValueError:
        return None


def rows(entry, code):
    """全市场表必须匹配目标，单品种表没有代码列时使用请求指定的品种。"""
    table = entry.get("table", {})
    for values in table.get("data", []):
        row = dict(zip(table["columns"], values, strict=True))
        args = entry["args"]
        raw = row.get("基金代码", row.get("代码", args.get("fund", args.get("symbol"))))
        raw = row.get("SEC_CODE", row.get("指数代码", raw))
        if symbol(raw) == code:
            yield row


def normalize(name, row, args):
    """返回原值、换算依据及标准值，量价不相容或字段残缺时只返回拒绝依据。"""
    kind, _, fields = SCHEMA[name]
    result = {"raw": [row.get(k) for k in fields]}
    if args.get("adjust") or args.get("period", "daily") != "daily":
        return dict(result, reason="复权或频率不符")
    if any(k not in row for k in fields):
        return dict(result, reason="字段变更")
    if any(v in (None, "", "--", "-") for v in result["raw"]):
        return dict(result, reason="空字段")
    try:
        nums = [Decimal(str(v).replace(",", "")) for v in result["raw"]]
    except InvalidOperation:
        return dict(result, reason="非法值")
    if any(not n.is_finite() or n <= 0 for n in nums):
        return dict(result, reason="非法值")
    if name == "sse":
        result["factor"] = "10000"
        nums[0] *= 10000
    if kind == "份额" and nums[0] != int(nums[0]):
        return dict(result, reason="非整数份额")
    if kind == "日线":
        op, hi, lo, close, vol, amount = nums
        if not lo <= op <= hi or not lo <= close <= hi:
            return dict(result, reason="高低价异常")
        # 对照接口字段约定和两种均价，拒绝用比率自动切换口径。
        ratios = [amount / vol, amount / (100 * vol)]
        result.update(vwap=list(map(str, ratios)), factor="0.01" if name == "sina" else "1")
        matches = [lo <= v <= hi for v in ratios]
        if matches != [name == "sina", name == "em"]:
            return dict(result, reason="单位待核实")
        nums[4] *= Decimal(result["factor"])
    return dict(result, value=dict(zip(STANDARD[kind], map(str, nums))))


def eligibility(code, day, suspension=False):
    """仅经证实的休市、未上市及该字段不适用的停牌可排除。"""
    if day < LISTED.get(code, "1900-01-01"):
        return "未上市"
    if day in CLOSED or day == "2026-12-20":
        return "休市"
    if suspension:
        return "停牌不适用"
    if day not in OPEN:
        return "待核实"
    return "应测"


def inspect_window(entry, code, expected, start=None, end=T):
    """按实际所属日期归组，保留全部重复值、拒绝原因及抽样以外的范围。"""
    name, args = entry["name"], entry["args"]
    kind, key, _ = SCHEMA[name]
    actual, valid, details = [], set(), defaultdict(list)
    unknown = seen = 0
    for row in rows(entry, code):
        seen += 1
        day = iso(row.get(key))
        if not day:
            unknown += 1
            continue
        actual.append(day)
        if day not in expected:
            continue
        item = normalize(name, row, args)
        if day > entry["observed"][:10]:
            item["reason"] = "未来日期"
        details[day].append(item)
    status, values = {}, {}
    for day in expected:
        batch = details.get(day, [])
        if entry["status"] != "有表":
            reason = entry["status"]
        elif not seen:
            reason = "缺目标代码"
        elif not batch:
            reason = "日期未知" if unknown else ("错日" if len(expected) == 1 else "缺日或截断")
        elif len(batch) > 1:
            reason = "重复键" if all(v == batch[0] for v in batch) else "重复异值"
        else:
            reason = batch[0].get("reason", "有效")
        eligible = eligibility(code, day)
        if eligible != "应测":
            reason = eligible + ("有返回" if batch else "")
        if reason == "有效":
            valid.add(day)
            values[day] = batch[0]["value"]
        status[day] = reason
    denominator = sum(eligibility(code, d) == "应测" for d in set(expected))
    if any(eligibility(code, d) == "待核实" for d in expected):
        denominator = None
    return dict(code=code, kind=kind, name=name, provider=entry["provider"],
                request=[start, end], actual=[min(actual), max(actual)] if actual else [],
                rows=seen, undated=unknown, distinct=len(set(actual)), status=status,
                coverage=[len(valid), denominator] if denominator else None,
                earliest=min(valid, default=None), values=values, details=dict(details))


def compare(left, right, steps=None):
    """逐字段输出绝对误差，未证实的精度按零容差处理；同源不作替代。"""
    steps = steps or {}
    overlap = sorted(left["values"].keys() & right["values"].keys())
    diffs = []
    for d in overlap:
        for key, a in left["values"][d].items():
            b = right["values"][d][key]
            delta = abs(Decimal(a) - Decimal(b))
            tolerance = sum(map(Decimal, steps.get(key, ("0", "0")))) / 2
            diffs.append(dict(day=d, field=key, a=a, b=b, delta=str(delta),
                              tolerance=str(tolerance), conflict=delta > tolerance))
    conflicts = sorted({r["day"] for r in diffs if r["conflict"]})
    independent = left["provider"] != right["provider"]
    return dict(overlap=overlap, independent=independent, differences=diffs, conflicts=conflicts,
                candidate=independent and len(overlap) >= 3 and not conflicts)


def visibility(observations):
    """首次可见只给上界，只有成功且可比的未披露观测可作下界。"""
    last = None
    for at, state in sorted(observations):
        if state == "有效":
            return {"after": last, "by": at, "published": None}
        if state == "未披露":
            last = at
    return {"after": None, "by": None, "published": None}

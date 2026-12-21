"""禁网复验。汇总只计算明确测过的日期，不能用历史行替代现场观测。"""
from collections import defaultdict
from datetime import datetime
from decimal import Decimal, InvalidOperation
from itertools import combinations

from .normalize import (LISTED, SCHEMA, SPAN_DAYS, compare, inspect_window, iso, rows,
                        symbol, visibility)
from .plan import ANCHORS, CODES, CORE, D, DAYS, GROUPS, SOURCES, T, preview


def report_state(verified=False, listed=False):
    """只区分正文可核验程度，不推算未列名机构的持仓。"""
    if not verified:
        return "正文未核实"
    return "该表列名" if listed else "该表未披露"


def extra(entry, code, day):
    """分开记录公告目录、累计快照及单分钟值，保留开盘集合竞价的额外时点。"""
    records = list(rows(entry, code))
    name = entry["name"]
    if not records:
        return {"status": "缺目标代码" if entry["status"] == "有表" else entry["status"]}
    if name == "report":
        selected = [r for r in records if any(s in str(r.get("公告标题"))
                                              for s in ("年度报告", "中期报告"))]
        return dict(status=report_state(), directory=selected[-4:])
    if name != "minute":
        return dict(status="累计快照", ticks=[
            dict(time=r.get("更新时间") or "未知", volume=r.get("成交量"),
                 amount=r.get("成交额"), price=r.get("最新价", r.get("最新"))) for r in records])
    # 右端点口径只用于定位待复核的时段，不能凭缺分钟推断停牌。
    grid = {f"{m // 60:02}:{m % 60:02}" for start in (570, 780)
            for m in range(start + 1, start + 121)}
    ticks = [(str(r.get("时间")), r.get("成交量"), r.get("成交额")) for r in records]
    points = [s[11:16] for s, _, _ in ticks if iso(s) == day and len(s) >= 16]
    # 未核实全时段与竞价规则前仅给出原量假设，不将部分时段外推到全天。
    result = dict(status="单分钟", ticks=ticks, missing=sorted(grid.difference(points)),
                outside=sorted(set(points) - grid), duplicates=len(points) - len(set(points)),
                  wrong_or_unknown=len(records) - len(points))
    if not any(result[k] for k in ("missing", "outside", "duplicates", "wrong_or_unknown")):
        try:
            volume = sum(Decimal(str(v)) for _, v, _ in ticks)
            amount = sum(Decimal(str(a)) for _, _, a in ticks)
        except InvalidOperation:
            result["invalid"] = "量额异常"
        else:
            if volume.is_finite() and amount.is_finite() and volume > 0 and amount > 0:
                result["totals"] = dict(as_shares=str(volume / 100), as_lots=str(volume),
                                        yuan=str(amount))
    return result


def targets(entry):
    """全市场按市场拆分，逐只接口保留请求代码，包括指数的前导零。"""
    name, args = entry["name"], entry["args"]
    if name in ("sh", "sz", "snapshot", "sse", "szse"):
        return CODES[:2] if name in ("sh", "sse") else CODES[2:]
    if name in ("ths", "spot", "quote"):
        return CODES
    return [symbol(args.get("fund", args.get("symbol")))]


def window(entry, group, day):
    """按计划限定应测点，完整原表和范围接口的首尾独立展示。"""
    args = entry["args"]
    start = iso(args.get("start_date", args.get("date", args.get("date_string"))))
    end = iso(args.get("end_date")) or start
    if group == "close":
        return [day], start, end
    if entry["name"] == "sina":
        code = symbol(args["symbol"])
        return sorted({LISTED[code], *ANCHORS, *SPAN_DAYS}), None, None
    if group == "span":
        return [d for d in SPAN_DAYS if start <= d <= end], start, end
    if group in ("depth", "controls") or (start and start == end):
        return [start], start, end
    return [d for d in (*ANCHORS, *DAYS) if (start or DAYS[0]) <= d <= (end or T)], start, end


def matrix(windows):
    """逐格汇总真实近期数据，遇同键冲突或多批次异值时排除对应日期。"""
    result = {}
    for code in CODES:
        for kind in CORE:
            relevant = [w for w in windows if w["group"] in ("recent", "official", "span") and w["live"]
                        and w["name"] != "snapshot"
                        and w["code"] == code and w["kind"] == kind]
            sources, conflicts = {}, set()
            for w in relevant:
                s = sources.setdefault(w["name"], dict(provider=w["provider"], values={}, refs=[], by_day={}))
                s["refs"].append(w["ref"])
                for d, v in w["values"].items():
                    if d in DAYS:
                        s["by_day"].setdefault(d, []).append(w["ref"])
                        if s["values"].setdefault(d, v) != v:
                            conflicts.add(d)
                conflicts.update(d for d in DAYS if w["status"].get(d) == "重复异值")
            comparisons = {}
            for left, right in combinations(sources, 2):
                comparison = compare(sources[left], sources[right])
                comparisons[left + "/" + right] = comparison
                conflicts.update(comparison["conflicts"])
            # 任一独立来源冲突都需先解释，不只看最接近的一对。
            candidates = [pair for pair, v in comparisons.items() if v["candidate"] and not conflicts]
            valid = {d for s in sources.values() for d in s["values"]} - conflicts
            result[code + "/" + kind] = dict(sources=sources, valid=sorted(valid),
                missing=sorted(set(DAYS) - valid), conflicts=sorted(conflicts), comparisons=comparisons,
                candidates=candidates)
    return result


def timing(batches):
    """按上海时间逐个接口验证时窗，确保相同标的两次盘中观测至少相隔五分钟。"""
    slots = [D + "T10:00", D + "T10:05", D + "T15:30", D + "T20:00", "2026-12-23T09:00"]
    hits = [[] for _ in slots]
    for label, batch in batches.items():
        p = batch["plan"]
        if not batch["live"] or p["group"] not in ("intraday", "close") or p["day"] != D:
            continue
        records = [r for r in batch["records"] if not r["retry"]]
        if not records or any("observed" not in r for r in records):
            continue
        times = [datetime.fromisoformat(r["observed"]) for r in records]
        for i, slot in enumerate(slots):
            if (i < 2) == (p["group"] == "intraday") and all(
                abs((t - datetime.fromisoformat(slot + "+08:00")).total_seconds()) <= 600 for t in times
            ):
                hits[i].append((label, times))
    pair = any(all((b - a).total_seconds() >= 300 for a, b in zip(first, second, strict=True))
               for _, first in hits[0] for _, second in hits[1])
    return dict(slots={s: [n for n, _ in h] for s, h in zip(slots, hits)},
                pair=pair, complete=pair and all(hits))


def summarize(batches):
    """按批次证据号重建明细、缺口和候选建议，只有真实完整批次参与机器验收。"""
    windows, extended, log = [], [], []
    attempted, required, stops = set(), {}, {}
    versions = {}
    observations = defaultdict(list)
    for label, b in batches.items():
        p, live = b["plan"], b["live"]
        group, day = p["group"], p["day"]
        calls = [[r["name"], r["args"]] for r in b["records"] if not r["retry"]]
        planned = [[n, a] for n, a in preview(group, day)["calls"]]
        if calls != planned:
            raise ValueError("计划不完整 " + label)
        versions[label] = dict(python=b["python"], akshare=b.get("akshare"),
                               interfaces=b["interfaces"], attempts=b["attempts"], planned=len(planned))
        if live:
            # 补测只能补同一组的同一请求。停源项需要真实限制证据，不能用手动跳过充数。
            for n, a in planned:
                required[group, n, str(sorted(a.items()))] = n
        for i, entry in enumerate(b["records"]):
            name = entry["name"]
            base = dict(group=group, live=live, ref=f"{label}/{entry.get('id', 'skip-' + str(i))}")
            if live and "id" in entry:
                attempted.add((group, name, str(sorted(entry["args"].items()))))
                if entry["status"] in ("限流", "拒绝访问", "敏感字段") and entry.get("error") != "SSLError":
                    stops.setdefault(entry["provider"], []).append(base["ref"])
            log.append(dict(base, **{k: v for k, v in entry.items() if k != "table"}))
            if name == "calendar" or "id" not in entry:
                continue
            for code in targets(entry):
                if name not in SCHEMA:
                    extended.append(dict(base, code=code, name=name, **extra(entry, code, day)))
                    continue
                w = inspect_window(entry, code, *window(entry, group, day))
                windows.append(dict(base, **w))
                if live and group == "close":
                    state = w["status"][day]
                    # 只有目标的确定历史行可证仍止于前一日，超时、空表和错日均不作下界。
                    if name == "sina" and w["actual"] and w["actual"][1] == T and day == D:
                        state = "未披露"
                    observations[f"{code}/{name}/{day}"].append((entry["finished"], state))
    core, slots = matrix(windows), timing(batches)
    missing = [k for k, v in core.items() if not v["valid"]]
    pending = set(GROUPS) - {key[0] for key in attempted}
    restricted, untested = [], []
    for key, name in required.items():
        if key in attempted:
            continue
        provider = SOURCES[name][0]
        if provider in stops:
            restricted.append(dict(request=key, evidence=stops[provider]))
        else:
            pending.add(key[0])
            untested.append(key)
    pending = sorted(pending)
    # 仅在完整日内序列与同日未复权日线同时可用时展示量额差，不据此自动纠正单位。
    for minute in extended:
        if minute["live"] and "totals" in minute:
            totals = minute["totals"]
            trade_date = iso(minute["ticks"][0][0])
            minute["daily"] = []
            for w in windows:
                if w["kind"] != "日线" or not w["live"] or w["code"] != minute["code"]:
                    continue
                daily = w["values"].get(trade_date)
                if daily:
                    minute["daily"].append(dict(
                        ref=w["ref"], yuan=str(Decimal(totals["yuan"]) - Decimal(daily["元"])),
                        as_lots=str(Decimal(totals["as_lots"]) - Decimal(daily["手"])),
                        as_shares=str(Decimal(totals["as_shares"]) - Decimal(daily["手"]))))
    return dict(passed=not missing and not pending and slots["complete"],
                core=core, missing=missing, pending=pending, timing=slots,
                versions=versions, untested=untested, restricted=restricted,
                visibility={k: visibility(v) for k, v in observations.items()},
                windows=windows, extended=extended, requests=log)

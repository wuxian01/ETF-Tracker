"""全量双向对账，保留原始元值和来源，不使用 API 展示值。"""
from collections import defaultdict
from decimal import Decimal, localcontext

from .snapshot import digest, encode

CENT = Decimal("0.01")


def total(values):
    """用十进制累加非空值，返回规范化字符串；整组为空时返回 None。"""
    nums = [Decimal(v) for v in values if v is not None]
    return format(sum(nums).normalize(), "f") if nums else None


def metrics(data):
    """按来源、日期和算法版本汇总核对指标，另列多来源分歧与各基金窗口有效天数。"""
    result = {}
    sources = defaultdict(dict)
    for t, value in [("share_daily", "shares"), ("nav_daily", "nav")]:
        for row in data[t].values():
            group = encode([t, row["code"], row["trade_date"]])
            sources[group][row["source"]] = row[value]
    for group, values in sources.items():
        if len(values) > 1:
            result["multi:" + group] = dict(sources=values, different=len(set(values.values())) > 1)

    bars = defaultdict(list)
    for r in data["bar"].values():
        bars[encode([r["ts"][:10], r["freq"], r["adj"]])].append(r)
    for group, rows in bars.items():
        result["bars:" + group] = {c: total(r[c] for r in rows) for c in ("volume", "amount")}

    daily, history = defaultdict(list), defaultdict(list)
    for row in data["flow_daily"].values():
        daily[row["method"], row["trade_date"]].append(row)
        history[row["method"], row["code"]].append(row)
    pool = {r["code"] for r in data["instrument"].values() if r["in_pool"]}
    for group, rows in daily.items():
        valid = [r for r in rows if r["cover"] and r["flow"] is not None]
        result["day:" + encode(group)] = dict(
            covered=len(valid), flow=total(r["flow"] for r in valid),
            full=bool(pool) and pool.issubset({r["code"] for r in valid}))
    for group, rows in history.items():
        # 按交易日升序排列，保证尾部切片取到最近记录。
        rows.sort(key=lambda r: r["trade_date"])
        for n in (1, 5, 20, "all"):
            window = rows if n == "all" else rows[-n:]
            valid = [r["flow"] for r in window if r["cover"] and r["flow"] is not None]
            result["window:" + encode([*group, n])] = dict(days=len(valid), flow=total(valid))
    return result


def compare(table, left, right, differences):
    """双向检查键和字段，将差异追加到 differences，金额按元标记是否超过一分钱。"""
    for k in sorted(left.keys() | right.keys()):
        if k not in left or k not in right:
            differences.append(dict(table=table, key=k, reason="缺失" if k in left else "额外",
                                    expected=left.get(k), actual=right.get(k), explained=False))
            continue
        for c, want in left[k].items():
            got = right[k][c]
            if want == got:
                continue
            diff = dict(table=table, key=k, field=c, expected=want, actual=got, explained=False)
            if c in ("amount", "flow") and None not in (want, got):
                delta = Decimal(got) - Decimal(want)
                diff.update(delta_yuan=str(delta), over_cent=abs(delta) > CENT)
            differences.append(diff)


def reconcile(wanted, actual, target_only):
    """核对预期并集与实库的全部记录及派生指标，返回明细、摘要与验收结果。"""
    differences, tables = [], {}
    with localcontext() as ctx:
        ctx.prec = 64
        for t, rows in wanted.items():
            # 先比较单条业务记录，避免同一天方向相反的金额差异在汇总时抵消。
            compare(t, rows, actual[t], differences)
            tables[t] = dict(expected=len(rows), actual=len(actual[t]), digest=digest(actual[t]))
        before, after = metrics(wanted), metrics(actual)
        compare("metrics", before, after, differences)
    return dict(tables=tables, target_only=target_only, metrics=after, differences=differences,
                summary=dict(rows=sum(len(r) for r in actual.values()), digest=digest(actual),
                             multi_source=sum(k.startswith("multi:") for k in after),
                             source_disagreements=sum(bool(r.get("different")) for r in after.values()),
                             full_days=sum(bool(r.get("full")) for r in after.values()),
                             covered=sum(r.get("covered", 0) for r in after.values()),
                             unexplained=len(differences), passed=not differences))

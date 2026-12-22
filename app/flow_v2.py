"""按上市市场的可信开市日计算净申赎，独立于 v1 历史结果。"""
from datetime import timedelta
from decimal import Decimal

from . import quality, store


def cutoff(c):
    """按 PostgreSQL 事务开始时的上海时间固定截止自然日，收盘前排除当日。"""
    return store.query(c, """SELECT ((transaction_timestamp() AT TIME ZONE 'Asia/Shanghai')
                           - interval '15 hours')::date AS d""").one()["d"]


def series(c, code, end=None):
    """按开市日返回份额、净值、折算后差分、金额与缺口原因，不写库。

    end 是已收盘的上海日期上限。只从首个候选日开始，缺少任一中间自然日的
    可信日历即中断相邻关系。普通日比例为 1，100 份折成 200 份后增至
    210 份，差分为 10 份，不能直接将 110 份计作申购。
    """
    end = end or cutoff(c)
    market = store.query(c, "SELECT market FROM instrument WHERE code=%s", (code,)).one()["market"]
    # 拒绝或撤回最后一条候选后仍需要显示对应缺口，起点不能只看有效记录。
    rows = store.query(c, """SELECT ts::date AS d,kind FROM source_observation
        WHERE code=%s AND kind IN ('份额','净值') AND ts::date<=%s GROUP BY 1,2""", (code, end))
    observed = {row["d"] for row in rows}
    if not observed:
        return []
    start = min(observed)
    calendar = {r["trade_date"]: r["is_open"] for r in store.query(c,
        """SELECT trade_date,is_open FROM trading_calendar WHERE market=%s
           AND confidence='verified' AND trade_date BETWEEN %s AND %s""", (market, start, end))}
    selected = {(r["d"], r["kind"]): r["value"] for r in store.query(c,
        """SELECT ts::date AS d,kind,value FROM effective_record WHERE code=%s
           AND method='v2' AND freq='1d' AND adj='none' AND kind IN ('份额','净值')
           AND ts::date BETWEEN %s AND %s""", (code, start, end))}
    # 同日有待核公告时先整体冻结，明确排除的公告不改变普通日比例。
    events = {r["d"]: r["factor"] for r in store.query(c, """
        SELECT effective_date AS d, CASE WHEN bool_or(status='pending') THEN NULL
            ELSE max(ratio) END AS factor FROM share_event WHERE code=%s
            AND status<>'dismissed' GROUP BY effective_date""", (code,))}

    # 遍历日历而非份额行。已证实休市不移动基期，未知日即使没有行情也切断基期。
    result = []
    prev = None
    unknown = False
    for offset in range((end - start).days + 1):
        d = start + timedelta(days=offset)
        flag = calendar.get(d)
        if flag == 0:
            continue
        if flag is None:
            prev, unknown = None, True
            if d not in observed:
                continue
        shares, nav = selected.get((d, "份额")), selected.get((d, "净值"))
        factor = events.get(d, Decimal(1))
        delta = amount = reason = None
        if unknown:
            reason = "日历未知"
        elif shares is None:
            reason = "缺份额"
        elif factor is None:
            reason = "折算待核"
        elif prev is None:
            reason = "缺基期"
        else:
            delta = shares - prev * factor
            if nav is None:
                reason = "缺单位净值"
            else:
                amount = delta * nav
        result.append(dict(day=d, shares=shares, nav=nav, delta=delta, amount=amount, reason=reason))
        if flag == 1:
            # 缺份额时 prev 必须清空；缺净值不影响下一日使用当日份额。
            prev, unknown = shares, False
    return result


def recompute(c, codes, end=None):
    """在同一事务内完整替换指定代码的 v2 结果，返回每只实际覆盖日数。

    完整重算包括修订日及下一开市日，按版本删除可清除已失效的尾行。
    任一插入失败时回滚全部替换，v1 行不参与读写。
    """
    counts = {}
    with store.transaction(c):
        end = end or cutoff(c)
        for code in codes:
            rows = series(c, code, end)
            # 先清除本版本所有旧日，再从可信日期轴重建，防止日历更正留下孤立行。
            c.exec_driver_sql("DELETE FROM flow_daily WHERE code=%s AND method='v2'", (code,))
            c.exec_driver_sql("""UPDATE quality_issue SET resolution='已重算'
                WHERE code=%s AND kind='净申赎' AND method='v2' AND resolution IS NULL""", (code,))
            if rows:
                c.exec_driver_sql("""INSERT INTO flow_daily(code,trade_date,flow,cover,method,computed_at)
                    VALUES (%s,%s,%s,%s,'v2',now())""",
                    [(code, r["day"], r["amount"], int(r["amount"] is not None)) for r in rows])
            # 已恢复的缺口保持已解决；本轮仍缺失的业务键由 issue 重新打开。
            for row in rows:
                if row["reason"]:
                    quality.issue(c, code, "净申赎", row["day"], row["reason"], "v2")
            counts[code] = sum(r["amount"] is not None for r in rows)
    return counts


def register_event(c, code, effective, announced, reference, ratio=None, status="pending"):
    """按公告登记折算并同步重算，返回更新后的覆盖数。调用端须持有采集锁。

    ratio 为每旧份对应的新份数，例如一拆二填 2。待核事件允许比例为空，
    确认时必须有公告日期、正比例和出处。冲突或重算失败时整笔回滚。
    """
    with store.transaction(c):
        c.exec_driver_sql("""INSERT INTO share_event(code,effective_date,announced,reference,ratio,status)
            VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT(code,effective_date,reference) DO UPDATE SET
            announced=excluded.announced,ratio=excluded.ratio,status=excluded.status""",
            (code, effective, announced, reference, ratio, status))
        # 在外层事务提交之前更新结果，中断时不能只改变折算状态而保留旧金额。
        return recompute(c, [code])

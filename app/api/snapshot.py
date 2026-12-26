"""从单个冻结批次重放逐日贡献。查询不接触可变的行情、事件或持仓池表。"""
from collections import defaultdict
from decimal import Decimal, localcontext

from ..backfill.plan import applicable


def select_snapshot(conn, ident, start, end):
    """显式编号按主键重放；首次查询按完整范围、完整池、生成时间及摘要选择一批。

    范围过滤使用计划表的小型定义，选定后才投影大快照；月与月之间不能拼接。
    """
    if ident:
        return conn.exec_driver_sql("SELECT digest,created_at,payload FROM history_snapshot WHERE digest=%s",
                                    (ident,)).mappings().first()
    return conn.exec_driver_sql("""SELECT s.digest,s.created_at,s.payload FROM history_snapshot s
        JOIN history_plan p ON p.id=s.plan WHERE p.definition->>'method'='v2'
        AND (%s::text IS NULL OR p.definition->>'start'<=%s)
        AND (%s::text IS NULL OR p.definition->>'end'>=%s)
        ORDER BY (jsonb_array_length(p.definition->'pool')=jsonb_array_length(p.definition->'full_codes'))
        DESC NULLS LAST,s.created_at DESC,s.digest LIMIT 1""",(start,start,end,end)).mappings().first()


class Snapshot:
    """索引一次请求的冻结输入。所有派生数据与可见性过滤均在本次请求内完成。"""

    def __init__(self, payload):
        """以唯一观测键建索引，避免详情、覆盖率与分页各自选取不同来源。"""
        self.plan = payload["plan"]
        self.values = {(r["code"],r["day"],r["kind"]):r for r in payload["values"]}
        self.events = defaultdict(list)
        for row in payload["events"]:
            self.events[row["code"],row["day"]].append(row)
        self.issues = defaultdict(set)
        for row in payload["issues"]:
            # 历史质量账没有公开时间，避免直接披露自由文本或未来证据标签。
            if row.get("visible") and row["visible"] <= row["key_text"][:10]:
                self.issues[row["code"],row["key_text"][:10]].add(row["kind"])
        self.products = sorted(self.plan["pool"],key=lambda row: row["code"])
        self.sample = len(self.products) != len(self.plan["full_codes"])

        # 同市场所有标的共享前一开市日，避免每行重新逆序扫描整段日历。
        self.previous = {}
        for market, axis in self.plan["calendar"].items():
            prior = None
            for day in sorted(axis):
                self.previous[market, day] = prior
                state = self.calendar(market, day)
                if state == "open":
                    prior = day
                elif state != "closed":
                    prior = None

    def facts(self, day):
        """先截断资料可见日，再由调用方检查左闭右开的生效区间。"""
        return [row for row in self.plan["facts"] if row["visible"]<=day]

    def calendar(self, market, day):
        """新版分别核验底表和当日可见的补录；旧版含未来补录的混合日历降级待核。"""
        axis = self.plan["calendar"][market]
        facts = self.facts(day)
        flags = applicable(facts,"calendar",market,day)
        if "calendar_base" in self.plan:
            base = self.plan["calendar_base"][market].get(day)
            if base:
                flags.add(base)
        else:
            later = [r for r in self.plan["facts"] if r["visible"]>day]
            if applicable(later,"calendar",market,day):
                return "unknown"
            flags.add(axis.get(day,"unknown"))
        return next(iter(flags)) if len(flags)==1 else "unknown"

    def contribution(self, product, day, facts, flag):
        """解释单个应测键。跨已确认休市寻找上个交易日，未知日或缺份额中断比较。"""
        code, market = product["code"],product["market"]
        previous = self.previous.get((market, day))
        if previous:
            listed = applicable(self.facts(previous), "listing", code, previous)
            if listed == {"out"} or len(listed) > 1 or (
                product.get("listed_date") and previous < product["listed_date"]
            ):
                previous = None
        evidence = {}
        def value(kind, on, field="value"):
            """读取同一选中观测的值和出处，缺字段只影响当前指标。"""
            row = self.values.get((code,on,kind))
            if row and row.get(field) is not None:
                evidence[f"{on}/{kind}"] = {k:row.get(k) for k in ("digest","batch")}
                return Decimal(row[field])
            return None
        shares, base, nav = value("份额",day),value("份额",previous),value("净值",day)
        amount = value("日线",day,"amount")
        events = [r for r in self.events[code,day] if r["status"]!="dismissed" and
                  (not r.get("announced") or r["announced"]<=day)]
        factor = Decimal(1)
        if events:
            r = events[0]
            factor = Decimal(r["ratio"]) if len(events)==1 and r.get("announced") and r["status"]=="confirmed" else None
            if factor is not None:
                evidence["event"] = r["reference"]
        # 应测字段可分别停采。例如净值缺口不应抹去同日已核实的成交额。
        skip = applicable(facts,"suspension",code,day)
        reasons = []
        flow = None
        if flag!="open":
            reasons.append("日历或上市边界待核")
            amount = None
        else:
            if None not in (shares,base,nav,factor) and not skip.intersection({"份额","净值"}):
                with localcontext() as ctx:
                    ctx.prec = 100
                    flow = (shares-base*factor)*nav
            else:
                for label,datum in [("缺当日份额",shares),("缺可比基期",base),("缺净值",nav),("折算待核",factor)]:
                    if datum is None:
                        reasons.append(label)
            if "日线" in skip:
                amount = None
        if skip:
            reasons.append("该字段当日免测")
        if amount is None:
            reasons.append("缺有效成交额")
        if reasons and self.issues.get((code, day)):
            reasons.append("冻结批次含待核记录")
        return dict(code=code,netFlow=money(flow),turnover=money(amount),shares=money(shares),
                    previousDate=previous,previousShares=money(base),nav=money(nav),ratio=money(factor),
                    evidence=evidence,reasons=reasons,index=sorted(applicable(facts,"index",code,day)),
                    netApplicable=not skip.intersection({"份额","净值"}),turnoverApplicable="日线" not in skip)

    def daily(self, day, scope):
        """按当日范围建立贡献行；仅有部分名单时返回已知贡献，并隐藏未知分母。"""
        facts = self.facts(day)
        known = scope=="current" or applicable(facts,"roster","*",day)=={"complete"}
        known = known and not self.sample
        rows, registered = [], set()
        flags = {p["market"]:self.calendar(p["market"],day) for p in self.products}
        for product in self.products:
            code = product["code"]
            groups = applicable(facts,"pool",code,day)
            listed = applicable(facts,"listing",code,day)
            if scope=="current" or any(r["code"]==code for r in facts):
                registered.add(code)
            if len(groups)>1 and scope!="current":
                known = False
                continue
            included = str(product["in_pool"])=="1" if scope=="current" else scope in groups
            if not included or listed=={"out"} or product.get("listed_date") and day<product["listed_date"]:
                continue
            flag = flags[product["market"]]
            if flag=="closed":
                continue
            if len(listed)>1 or not listed and not product.get("listed_date"):
                flag = "unknown"
            if flag=="unknown":
                known = False
            rows.append(self.contribution(product,day,facts,flag))
        status = "closed" if set(flags.values())=={"closed"} else "unknown" if "unknown" in flags.values() else "open"
        # 休市日两个指标均无应测键，即使该批只包含部分样本。
        if status == "closed":
            known = True
        summary = dict(date=day,status=status,netFlow=metric(rows,"netFlow",known and status!="unknown"),
                       turnover=metric(rows,"turnover",known and status!="unknown"),
                       gaps=sorted({reason for row in rows for reason in row["reasons"]}))
        return summary,rows,registered


def money(amount):
    """以定点元字符串输出完整精度，缺证据保留 JSON null。"""
    return format(amount,"f") if amount is not None else None


def metric(rows, key, known):
    """逐指标统计应测和有效数。零额参与计数，全缺或应测为零时无金额。"""
    field = "netApplicable" if key=="netFlow" else "turnoverApplicable"
    eligible = [r for r in rows if r[field]]
    values = [Decimal(r[key]) for r in eligible if r[key] is not None]
    count, expected = len(values),len(eligible) if known else None
    if not known:
        status = "unknown"
    elif not expected:
        status = "not_applicable"
    elif count==expected:
        status = "complete"
    else:
        status = "partial" if count else "missing"
    with localcontext() as ctx:
        ctx.prec = 100
        return dict(amount=money(sum(values)) if values else None,effectiveCount=count,
                    expectedCount=expected,coverageRate=count/expected if expected else None,status=status)

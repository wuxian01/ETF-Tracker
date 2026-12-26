"""从单个 PostgreSQL 快照冻结对账输入，报告重放只依赖冻结文件。"""
import csv
import json
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

from .. import quality
from .plan import CORE, applicable, dates, digest, records


def freeze(conn, ident):
    """在调用方的一致性事务内复制资料、有效值、计算结果及请求状态，返回内容摘要。

    包括报告首日前的基期。金额按十进制文本保存，避免导出再导入出现浮点尾差。
    已生成的快照按内容寻址，后续补录产生新的快照。
    """
    plan, baseline = conn.exec_driver_sql("SELECT definition,baseline FROM history_plan WHERE id=%s",(ident,)).one()
    codes = [p["code"] for p in plan["pool"]]
    begin = min(min(axis) for axis in plan["calendar"].values())
    params = (codes,begin,plan["end"])
    # 成交额与收盘价来自同一有效观测，避免用另一来源的日线补齐成交额。
    values = records(conn,"""SELECT e.code,e.ts::date AS day,e.kind,e.value,e.payload->>'元' AS amount,o.digest,o.batch
        FROM effective_record e JOIN source_observation o ON o.id=e.observation_id
        WHERE e.method='v2' AND e.freq='1d' AND e.adj='none' AND e.code=ANY(%s) AND e.ts::date BETWEEN %s AND %s
        ORDER BY 1,2,3""",params)
    flows = records(conn,"""SELECT code,trade_date AS day,flow,cover FROM flow_daily WHERE method='v2'
        AND code=ANY(%s) AND trade_date BETWEEN %s AND %s ORDER BY 1,2""",params)
    events = records(conn,"""SELECT code,effective_date AS day,announced,ratio,status,reference FROM share_event
        WHERE code=ANY(%s) AND effective_date BETWEEN %s AND %s ORDER BY 1,2,reference""",params)
    issues = records(conn,"""SELECT code,kind,key_text,reason,evidence FROM quality_issue
        WHERE method='v2' AND resolution IS NULL AND code=ANY(%s) ORDER BY 1,2,3,4,5""",(codes,))
    requests = [dict(r) for r in conn.exec_driver_sql("""SELECT task,state,attempts,history,
        evidence->>'digest' AS digest,evidence->'points' AS points FROM history_request
        WHERE plan=%s ORDER BY id""",(ident,)).mappings()]
    payload = dict(format_version=2,plan=plan,plan_id=ident,baseline=baseline,values=values,flows=flows,
                   events=events,issues=issues,requests=requests)
    key = digest(payload)
    conn.exec_driver_sql("INSERT INTO history_snapshot(digest,plan,payload) VALUES (%s,%s,%s::jsonb) ON CONFLICT DO NOTHING",
                         (key,ident,quality.encode(payload)))
    return key,payload


def analyse(data):
    """逐日独立计算应测数、覆盖与差异，以元对账后再按成分汇总。

    自然日轴遇未知即清除前值，确认休市可跨过。折算日用当日份额减去已换算
    的上一开市日份额。缺值与真实零各自比较，即使两只基金误差相抵也逐笔列出。
    """
    plan = data["plan"]
    facts = plan["facts"]
    fields = plan["fields"]
    values = {(r["code"],r["day"],r["kind"]):Decimal(r["value"]) for r in data["values"]}
    ledger = {(r["code"],r["day"]):r for r in data["flows"]}
    events = defaultdict(list)
    for row in data["events"]:
        if row["status"]!="dismissed":
            events[row["code"],row["day"]].append(row)
    reasons = defaultdict(set)
    provenance = defaultdict(list)
    for row in data["issues"]:
        key = row["code"],row["key_text"][:10],row["kind"]
        reasons[key].add(row["reason"])
        provenance[key].append(row["evidence"])
    indices = {}
    for r in data["requests"]:
        t = r["task"]
        if t["source"] in ("cs","cni"):
            for day in t["days"]:
                indices[t["codes"][0],day] = ((r["points"] or {}).get(day),r["state"],r["digest"])
        else:
            kind = {"sse":"份额","szse":"份额","nav":"净值","sina":"日线","em":"日线"}[t["source"]]
            for c in t["codes"]:
                for day in t["days"]:
                    reasons[c,day,kind].add({"done":"缺日","pending":"未尝试","running":"中断"}.get(r["state"],r["state"]))
    gaps, differences, summaries = [], [], []
    totals = defaultdict(list)
    for product in plan["pool"]:
        code = product["code"]
        counts = {k:[] for k in fields}
        expected = defaultdict(int)
        unknown = defaultdict(int)
        previous = None
        for day, flag in sorted(plan["calendar"][product["market"]].items()):
            listed = applicable(facts,"listing",code,day)
            outside = listed=={"out"} or product["listed_date"] and day<product["listed_date"]
            # 上市前的未知日历也不产生应测键；资料明确未上市时同步清除基期。
            if flag=="closed" or outside:
                if outside:
                    previous = None
                continue
            shares = values.get((code,day,"份额"))
            nav = values.get((code,day,"净值"))
            prior,previous = previous,shares if flag=="open" and len(listed)<=1 else None
            if day<plan["start"]:
                continue
            members = applicable(facts,"pool",code,day)
            group = next(iter(members)) if len(members)==1 else "unknown"
            # 完整名单声明可证明未列入者不在当日池中，冲突资料仍优先标待核。
            if not members and applicable(facts,"roster","*",day)=={"complete"}:
                group = "out"
            uncertain = flag=="unknown" or len(listed)>1 or (not listed and not product["listed_date"])
            exclusions = applicable(facts,"suspension",code,day)
            usable = []
            for kind in fields:
                if kind in exclusions:
                    continue
                valid = (code,day,kind) in values
                if uncertain:
                    unknown[kind] += 1
                    why = ["日历或上市边界待核"]
                else:
                    expected[kind] += 1
                    usable.append(valid)
                    if valid:
                        counts[kind].append(day)
                        continue
                    why = sorted(reasons[code,day,kind] or {"未尝试"})
                    # 具体字段错误优先于一般缺日，所有其他原因保留在明细中。
                    why.sort(key=lambda reason: reason in ("缺日","未尝试"))
                gaps.append((code,day,kind,why[0],"、".join(why),"、".join(provenance[code,day,kind])))
            # 用上一可信开市日的份额和公告比例独立验算，账面金额只在下方读取。
            event = events[code,day]
            factor = Decimal(1)
            if event:
                factor = Decimal(event[0]["ratio"]) if len(event)==1 and event[0]["status"]=="confirmed" else None
            amount = None
            if not uncertain and None not in (shares,prior,nav,factor):
                amount = (shares-prior*factor)*nav
            actual = ledger.get((code,day))
            actual_amount = Decimal(actual["flow"]) if actual and actual["flow"] is not None else None
            if not uncertain and (amount!=actual_amount or (actual and int(actual["cover"])!=int(amount is not None))
                                  or (actual is None and (shares is not None or nav is not None))):
                differences.append((code,day,amount,actual_amount,"缺行" if actual is None else "金额或覆盖"))
            # 逐代码金额和覆盖校验先于池聚合，防止正负误差相抵。
            totals[day].append((code,group,uncertain,usable,amount,actual_amount))
        for kind in fields:
            rows = counts[kind]
            denom = expected[kind]
            rate = Decimal(len(rows))/denom if denom and not unknown[kind] else None
            summaries.append((code,kind,rows[0] if rows else None,rows[-1] if rows else None,
                              denom,len(rows),unknown[kind],rate))
    # 先完成逐键对账，再分别聚合当前池回溯、历史跟踪池与观察池。
    daily = []
    for day in dates(plan["start"],plan["end"]):
        for scope in ("current","track","observe"):
            rows = totals[day]
            current = {p["code"] for p in plan["pool"] if p["in_pool"]=="1"}
            members = [r for r in rows if (scope=="current" and r[0] in current) or r[1]==scope]
            uncertain = any(r[2] for r in members)
            if scope!="current":
                # 试点只选部分标的时，不能把小样本描述为历史全池完整。
                omitted = set(plan["full_codes"])-{p["code"] for p in plan["pool"]}
                uncertain |= any(scope in applicable(facts,"pool",c,day) for c in omitted)
                uncertain |= applicable(facts,"roster","*",day)!={"complete"} or any(r[1]=="unknown" for r in rows)
            known = [r for r in members if not r[2]]
            den = sum(len(r[3]) for r in known)
            num = sum(sum(r[3]) for r in known)
            amounts = [r[4] for r in known if r[4] is not None]
            actual = [r[5] for r in known if r[5] is not None]
            daily.append((day,scope,"待核" if uncertain else "已知" if members else "不适用",
                          den,num,len(known),len(amounts),sum(amounts) if amounts else None,
                          sum(actual) if actual else None,
                          bool(den and num==den and not uncertain and set(fields)==set(CORE)),
                          bool(known and len(amounts)==len(known) and not uncertain)))
    # 关系按日期导出，多个候选并列保留。读者可以核对同一基金何时换了指数。
    links = []
    for p in plan["pool"]:
        for day in dates(plan["start"],plan["end"]):
            links_at_day = sorted(applicable(facts,"index",p["code"],day))
            links.append((p["code"],day,"已确认" if len(links_at_day)==1 else "待核","、".join(links_at_day)))
    return {"links":links,"coverage":summaries,"gaps":gaps,"daily":daily,"differences":differences,
            "indices":[(*key,*value) for key,value in sorted(indices.items())]}


HEADERS = {"links":"代码 日期 关系状态 指数代码","coverage":"代码 字段 首日 末日 已知应测 有效 待核 覆盖率","gaps":"代码 日期 字段 主因 全部原因 证据",
           "daily":"日期 池 范围 核心应测 核心有效 应测标的 净额覆盖 复算元 账面元 核心完整 净额完整",
           "differences":"代码 日期 复算元 账面元 原因","indices":"指数 日期 收盘点数 分片状态 原件摘要"}


def export(payload, root):
    """按快照摘要导出 UTF-8 CSV、输入索引和 Markdown。在临时目录写完再发布。

    输出路径含摘要，多次重放产生相同内容。缺失值写空格位，零额写数字零。
    """
    from tempfile import TemporaryDirectory
    root = Path(root)
    root.mkdir(parents=True,exist_ok=True)
    key = digest(payload)
    dest = root/key
    with TemporaryDirectory(dir=root) as tmp:
        stage = Path(tmp)/key
        stage.mkdir()
        tables = analyse(payload)
        for name, rows in tables.items():
            with (stage/(name+".csv")).open("w",encoding="utf-8",newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(HEADERS[name].split())
                writer.writerows(rows)
        (stage/"input.json").write_text(quality.encode(payload))
        p = payload["plan"]
        (stage/"report.md").write_text(f"# 历史覆盖报告\n\n{p['start']} 至 {p['end']}，"
            f"{len(p['pool'])} 只标的。有效口径 v2。\n\n"
            f"逐键缺口 {len(tables['gaps'])} 项，计算差异 {len(tables['differences'])} 项。\n\n"
            "详见 coverage.csv、daily.csv、gaps.csv、indices.csv 和 differences.csv。\n")
        if dest.exists():
            if any(not (dest/f.name).is_file() or (dest/f.name).read_bytes()!=f.read_bytes() for f in stage.iterdir()):
                raise ValueError("已有报告与冻结输入不一致")
        else:
            stage.rename(dest)
    return dest

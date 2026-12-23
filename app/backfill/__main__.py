"""历史作业 CLI，可用 python -m app.backfill --help 查看参数。"""
import argparse
import json
from pathlib import Path

from .. import flow_v2, store
from . import plan, report, runner


def main(argv=None):
    """解析历史操作并管理事务边界，返回计划、执行摘要或报告目录。

    plan 的资料文件由带来源的区间记录组成。report --input 从冻结文件重放，
    无需数据库或网络。run/resume 每次最多消耗计划所列的一轮预算。
    """
    parser = argparse.ArgumentParser(description="历史补采与覆盖报告")
    subs = parser.add_subparsers(dest="command", required=True)
    create = subs.add_parser("plan")
    create.add_argument("--start",required=True)
    create.add_argument("--end")
    create.add_argument("--facts",type=Path,required=True)
    create.add_argument("--codes",nargs="+")
    create.add_argument("--fields",choices=plan.CORE,nargs="+",default=plan.CORE)
    create.add_argument("--sources",choices=plan.ENDPOINTS,nargs="+",default=plan.ENDPOINTS)
    create.add_argument("--budget",type=int,default=120)
    for name in ("run","resume"):
        subs.add_parser(name).add_argument("id")
    output = subs.add_parser("report")
    target = output.add_mutually_exclusive_group(required=True)
    target.add_argument("--id")
    target.add_argument("--input",type=Path)
    output.add_argument("--output",type=Path,required=True)
    args = parser.parse_args(argv)
    if args.command=="report" and args.input:
        payload = json.loads(args.input.read_text())
        # 从标准报告目录重放时，验证目录名内的输入摘要，避免把改动过的文件当成原件。
        parent = args.input.parent.name
        if len(parent)==64 and parent!=plan.digest(payload):
            raise ValueError("冻结输入的内容与报告摘要不符")
        return str(report.export(payload,args.output))
    with store.connect() as conn:
        if args.command in ("run","resume"):
            return runner.execute(conn,args.id)
        # 事务的一致性快照覆盖计划的基线、源表和派生金额，避免多次查询跨批次。
        if args.command=="plan":
            with conn.begin():
                conn.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                end = args.end
                if end is None:
                    # 只用已经确认开市且收盘的日期冻结 T，周末不伪造交易日。
                    last = conn.exec_driver_sql("""SELECT max(trade_date) FROM trading_calendar
                        WHERE confidence='verified' AND is_open=1 AND trade_date<=%s""",
                        (flow_v2.cutoff(conn),)).scalar()
                    if not last:
                        raise ValueError("缺少已确认收盘日，请提供有日历依据的 --end")
                    end = str(last)
                ident, estimate = plan.create(conn,args.start,end,json.loads(args.facts.read_text()),
                                              args.codes,args.fields,args.budget,args.sources)
            return dict(id=ident,estimate=estimate)
        # 对账读取已有账面值。生成报告时重算会掩盖已发生的计算差异。
        with conn.begin():
            conn.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            _,payload = report.freeze(conn,args.id)
        return str(report.export(payload,args.output))


if __name__=="__main__":
    print(json.dumps(main(),ensure_ascii=False,indent=2))

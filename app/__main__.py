"""命令行入口。

用法：
  python -m app init                 初始化：写持仓池、刷新日历
  python -m app calendar             刷新交易日历
  python -m app daily                采集日线（持仓池）
  python -m app minute               采集分钟线（持仓池，仅东财源）
  python -m app quotes               采集盘中快照
  python -m app shares [YYYY-MM-DD]  采集份额（默认最近完整交易日）
  python -m app backfill-shares [N]  回补沪深份额历史 N 个交易日（默认 120）
  python -m app navs                 采集单位净值
  python -m app flow                 重算净申赎
  python -m app all                  顺序执行 daily / shares / navs / flow（盘后）
  python -m app update [--force]     盘后一键更新（交易日门禁 + 全部步骤，带数据库锁）
  python -m app catchup [N]          回补最近 N 个交易日的份额/净值/申赎（默认 30）
  python -m app serve [--port N]     启动 FastAPI 服务
                                     默认 127.0.0.1:8000；部署时可用
                                     ETF_HOST=0.0.0.0 / PORT=8000 覆盖
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys

from . import config, store


def _print(title: str, result: dict) -> None:
    """按任务标题输出中文 JSON，日期等非原生类型转为字符串。"""
    print(f"[{title}] " + json.dumps(result, ensure_ascii=False, default=str))


def main(argv: list[str] | None = None) -> int:
    """解析命令并持锁采集或重算，Web 服务单独启动。v2 采集全失败返回非零退出码。"""
    parser = argparse.ArgumentParser(prog="app", description="ETF-Tracker 采集与查询")
    parser.add_argument("command", choices=[
        "init", "calendar", "daily", "minute", "quotes", "shares", "backfill-shares", "navs", "flow", "all", "update", "catchup", "serve",
    ])
    parser.add_argument("arg", nargs="?", help="shares 的目标日期 / backfill-shares 或 catchup 的天数")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--force", action="store_true", help="update 强制在非交易日也执行")
    parser.add_argument("--log", default="INFO")
    args = parser.parse_args(argv)

    logging.basicConfig(level=getattr(logging, args.log.upper(), logging.INFO),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s", stream=sys.stderr)

    if args.command == "serve":
        import uvicorn
        host = os.getenv("ETF_HOST", "127.0.0.1")
        port = int(os.getenv("PORT", str(args.port)))
        uvicorn.run("app.api.main:app", host=host, port=port, log_level=args.log.lower())
        return 0

    config.ensure_dirs()
    from .ingest import jobs
    from . import calendar as cal

    with store.connect() as conn, store.collection_lock(conn) as acquired:
        if not acquired:
            _print(args.command, {"status": "skipped", "reason": "已有采集进程在运行"})
            return 0
        # v2 在同一把会话锁下切换整条采集路径，禁止用旧写入器污染兼容表。
        if config.FLOW_METHOD_VERSION == "v2" and args.command not in ("init", "calendar", "flow", "quotes"):
            from .ingest import verified
            result = verified.run(conn, args.command, args.arg, args.force)
            _print(args.command, result)
            return int(result["status"] == "failed")
        if args.command == "init":
            n = jobs.sync_instruments(conn)
            c = cal.refresh_calendar(conn)
            _print("instruments", {"rows": n})
            _print("calendar", c)
        elif args.command == "calendar":
            _print("calendar", cal.refresh_calendar(conn))
        elif args.command == "daily":
            _print("daily_bars", jobs.ingest_daily_bars(conn))
        elif args.command == "minute":
            _print("minute_bars", jobs.ingest_minute_bars(conn))
        elif args.command == "quotes":
            _print("quotes", jobs.ingest_quotes(conn))
        elif args.command == "shares":
            _print("shares", jobs.ingest_shares(conn, target_date=args.arg))
        elif args.command == "backfill-shares":
            days = int(args.arg) if args.arg else 120
            _print("backfill_shares", jobs.backfill_shares(conn, days))
        elif args.command == "navs":
            _print("navs", jobs.ingest_navs(conn))
        elif args.command == "flow":
            _print("recompute_flow", jobs.recompute(conn))
        elif args.command == "all":
            _print("daily_bars", jobs.ingest_daily_bars(conn))
            _print("shares", jobs.ingest_shares(conn))
            _print("navs", jobs.ingest_navs(conn))
            _print("recompute_flow", jobs.recompute(conn))
        elif args.command == "update":
            _print("daily_update", jobs.daily_update(conn, force=args.force))
        elif args.command == "catchup":
            days = int(args.arg) if args.arg else 30
            _print("catchup", jobs.catchup(conn, days))
    return 0


if __name__ == "__main__":
    sys.exit(main())

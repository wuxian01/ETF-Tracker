"""python -m app.history --help"""
import argparse
import json
import sys
from pathlib import Path

from .snapshot import Blocked, backup, checked


def main(argv=None):
    """解析迁移子命令并输出 JSON 摘要，默认只读试算，运行失败返回 1。"""
    parser = argparse.ArgumentParser(description="SQLite 离线历史迁移，默认只读试算")
    parser.add_argument("action", nargs="?", default="plan",
                        choices=["backup", "plan", "execute", "resume", "verify", "restore-check", "check-live"])
    parser.add_argument("--run", required=True, type=Path, help="本次私有备份及报告目录")
    parser.add_argument("--source", type=Path, default=Path("data/etf.db"))
    parser.add_argument("--report", type=Path, help="已通过的试算文件")
    args = parser.parse_args(argv)
    try:
        if args.action == "backup":
            result = backup(args.source, args.run)
        else:
            path, sha = checked(args.run)
            from .runner import run
            result = run(args, path, sha)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except Blocked as exc:
        print(str(exc), file=sys.stderr)
    except Exception as exc:
        # 驱动异常可能含口令、参数或原始数据。
        print(f"{type(exc).__name__}，请检查文件、权限、连接及数据库结构", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())

"""本地披露命令，输出只含对账字段，不打印原始异常。"""
import argparse
import json
from pathlib import Path

from sqlalchemy.exc import SQLAlchemyError

from app import store
from .evidence import Invalid
from .archive import stage
from .review import review
from .audit import audit


def main(argv=None):
    """读取本地 JSON 清单，返回 0 表示全部成功，1 表示存在待处理项，2 表示输入或执行失败。"""
    parser = argparse.ArgumentParser(prog="python -m app.disclosure")
    commands = parser.add_subparsers(dest="command", required=True)
    upload = commands.add_parser("stage")
    upload.add_argument("input", type=Path)
    upload.add_argument("--root", type=Path, required=True)
    upload.add_argument("--dry-run", action="store_true")
    commands.add_parser("review").add_argument("input", type=Path)
    scope = commands.add_parser("audit").add_mutually_exclusive_group(required=True)
    scope.add_argument("--manifest", dest="input", type=Path)
    scope.add_argument("--report-id", type=int)
    args = parser.parse_args(argv)
    try:
        payload = json.loads(args.input.read_text(encoding="utf-8")) if args.input else None
        if args.command == "audit":
            with store.connect() as conn:
                result = audit(conn, payload, args.report_id)
        elif args.command == "stage" and args.dry_run:
            result = stage(payload, args.root)
        else:
            # 互斥覆盖整个写作业，每份报告仍独立提交，错误退出也必须释放锁。
            with store.connect() as conn, store.collection_lock(conn) as acquired:
                if not acquired:
                    raise Invalid("busy")
                result = review(conn, payload) if args.command == "review" else stage(payload, args.root, conn)
    except (Invalid, OSError, ValueError, SQLAlchemyError) as exc:
        # 驱动异常可能包含查询参数，文件异常可能包含个人目录，只输出受控类别。
        print(json.dumps({"error": str(exc) if isinstance(exc, Invalid) else "input_or_storage"}))
        return 2
    print(json.dumps(result, default=str, ensure_ascii=False))
    return int(bool(result.get("failed")))


if __name__ == "__main__":
    raise SystemExit(main())

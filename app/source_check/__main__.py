"""python -m app.source_check 默认仅预览。"""
import argparse
from datetime import date
import json
import re
import sys

from .capture import ROOT, collect, read_batch
from .plan import GROUPS, SOURCES, T, preview


def main(argv=None):
    """按显式模式执行预览、联网取证或离线复验，未通过时返回非零值。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", nargs="?", default="plan", choices=["plan", "run", "replay"])
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--group", choices=GROUPS, default="recent")
    parser.add_argument("--day", default=T)
    parser.add_argument("--batch", nargs="+")
    parser.add_argument("--hold", nargs="+", choices=sorted({s[0] for s in SOURCES.values()}))
    parser.add_argument("--only", nargs="+", choices=sorted(SOURCES))
    a = parser.parse_args(argv)
    try:
        a.day = date.fromisoformat(a.day).isoformat()
    except ValueError:
        parser.error("日期无效")
    plan = preview(a.group, a.day)
    if a.hold:
        plan["hold"] = a.hold
    if a.only:
        plan["only"] = a.only
    if a.action == "plan":
        print(json.dumps(plan, ensure_ascii=False))
        return 0
    if not a.batch or any(not re.fullmatch("[a-zA-Z0-9_-]+", b) for b in a.batch):
        parser.error("请指定安全的批次名")
    if a.action == "run" and (not a.live or len(a.batch) != 1):
        parser.error("联网实测需要 --live 及唯一的新批次名")
    try:
        if a.action == "run":
            print("实际调用", collect(plan, ROOT / a.batch[0]))
            return 0
        from .report import summarize
        batches = {}
        for batch in a.batch:
            try:
                batches[batch] = read_batch(ROOT / batch)
            except (OSError, ValueError, KeyError, TypeError):
                print(f"{batch} 证据损坏，该批次所有结论失效", file=sys.stderr)
                return 2
        result = summarize(batches)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["passed"] else 1
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print("批次或证据无效", type(exc).__name__, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

"""v0.2.2 五轮一次性现场验证。prepare 只生成本地副本，run --live 才允许采样。"""
import argparse
import json
import os
import plistlib
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

from .capture import ROOT, ZONE, collect, read_batch, sha
from .plan import D, SLOTS, preview
from .report import summarize

LABEL = "com.etftracker.sourcecheck." + D.replace("-", "")
PLIST = Path.home() / "Library/LaunchAgents" / (LABEL + ".plist")
WORK = ROOT / LABEL
BASE = ("recent", "sz", "extra", "controls", "span", "depth", "boundary", "official")
BATCHES = tuple(D.replace("-", "") + "_" + s for s in ("am1", "am2", "pm1", "pm2", "next"))
TIMES = tuple(datetime.fromisoformat(t).replace(tzinfo=ZONE) for t in SLOTS)
WINDOW = timedelta(minutes=10)


def clock():
    """返回带上海时区的实际时刻，调度和超窗判断共用这一时钟。"""
    return datetime.now(ZONE)


def prepare():
    """在私有目录冻结采样模块和日历配置，返回待安装的 plist 路径。

    要求在项目根目录用本项目虚拟环境运行。只复制独立工具的 Python 文件，
    不带业务配置。已存在的批次和部署目录禁止覆盖，避免混用两次实验。
    """
    if any((ROOT / name).exists() for name in BATCHES):
        raise FileExistsError("已有同名现场批次")
    WORK.mkdir(mode=0o700, parents=True, exist_ok=False)
    bundle = WORK / "runtime"
    bundle.mkdir()
    # 运行期间用户可能切换 Git 分支。固定本次已验证的实现和虚拟环境入口。
    for source in Path(__file__).parent.glob("*.py"):
        shutil.copyfile(source, bundle / source.name)

    # launchd 不支持年份。在应用内另核验完整日期，末轮后一分钟的额外唤醒
    # 只负责过期清理，以防末轮因睡眠或异常没有执行完毕。
    alarms = (*TIMES, TIMES[-1] + WINDOW + timedelta(minutes=1))
    config = dict(
        Label=LABEL, WorkingDirectory=str(WORK.resolve()), RunAtLoad=True,
        ProgramArguments=["/usr/bin/env", "-i", "HOME=" + str(Path.home()),
                          "PATH=/usr/bin:/bin:/usr/sbin:/sbin", "TZ=Asia/Shanghai",
                          sys.executable, "-E", "-s", "-B", "-u", "-m", "runtime.launchd",
                          "run", "--live"],
        StartCalendarInterval=[dict(Month=t.month, Day=t.day, Hour=t.hour, Minute=t.minute)
                               for t in alarms],
        StandardOutPath=str(WORK.resolve() / "events.log"),
        StandardErrorPath=str(WORK.resolve() / "errors.log"))
    target = WORK / PLIST.name
    target.write_bytes(plistlib.dumps(config))
    return target.resolve()


def dispatch():
    """依次执行已到时且未占用的轮次，返回本次是否应终止调度。

    以批次目录作一次性占位，异常退出后保留不完整证据。唤醒太晚时只记录缺口。
    若首轮在 10:01:20 完成，第二轮最早 10:06:20 执行，不能强行在 10:05 发请求。
    """
    for index, (name, target) in enumerate(zip(BATCHES, TIMES)):
        path = ROOT / name
        deadline = target + WINDOW
        if clock() < target:
            return False
        if path.exists():
            continue
        if clock() > deadline:
            print(clock(), name, "已错过，跳过采样")
            continue

        # launchd 同一标签不会并发运行。若第二次唤醒紧接首轮，按最后一次
        # 实际请求结束时间等待，避免单个慢接口压缩两次观测的间隔。
        if index == 1:
            journal = ROOT / BATCHES[0] / "journal.jsonl"
            if journal.exists():
                last = json.loads(journal.read_bytes().splitlines()[-1])
                earliest = datetime.fromisoformat(last["finished"]) + timedelta(seconds=301)
                if earliest > deadline:
                    print(clock(), name, "间隔不足，跳过")
                    continue
                time.sleep(max(0, (earliest - clock()).total_seconds()))

        # 只向采集器传 D，次日 09:00 也不得改为次日的业务日期。
        group = "intraday" if index < 2 else "close"
        plan = dict(preview(group, D), deadline=deadline.isoformat())
        print(clock(), name, "启动")
        count = collect(plan, path)
        batch = read_batch(path)
        states = [entry["status"] for entry in batch["records"]]
        print(clock(), name, count, states)
    return True


def review():
    """在本机对历史和已产生的现场证据独立重放两遍，保存一致的报告。

    缺轮只记录缺口，已存在但损坏的批次必须报错。输出包含原始字段和
    来源时点，仅存于 Git 忽略目录。结果按摘要命名以避免覆盖先前证据。
    """
    names = ["dec21_" + group for group in BASE]
    names.extend(name for name in BATCHES if (ROOT / name).is_dir())
    previous = None
    for _ in range(2):
        # 每次重新读取文件并校验 SHA-256，防止只复用第一次的内存结果。
        result = summarize({name: read_batch(ROOT / name) for name in names})
        raw = json.dumps(result, ensure_ascii=False, indent=2).encode() + b"\n"
        if previous is not None and previous != raw:
            raise ValueError("两次重放结果不一致")
        previous = raw
    digest = sha(raw)
    target = WORK / ("review-" + digest[:12] + ".json")
    if not target.exists():
        target.write_bytes(raw)
    print(clock(), "复验", digest, result["timing"], "机器检查", result["passed"])


def retire():
    """只清理本次安装且内容未变的用户代理，保留所有已采集的证据和日志。

    先移走登录时加载的配置，再卸载当前标签。卸载可能终止当前进程，
    因此所有复验与落盘必须在调用本函数前结束。
    """
    if PLIST.is_symlink() or PLIST.read_bytes() != (WORK / PLIST.name).read_bytes():
        raise RuntimeError("任务配置发生变化，停止自动移除")
    PLIST.unlink()
    print(clock(), "本次计划结束，卸载", LABEL, flush=True)
    subprocess.run(["/bin/launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}"], check=True)


def main():
    """解析显式部署或实测命令，过期或末轮结束后即使复验失败也停止调度。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "run"))
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    if args.action == "prepare":
        print(prepare())
        return
    if not args.live:
        parser.error("需要 --live")

    # 只允许从冻结的部署目录运行。先导入固定代码，再回到项目根目录保存证据。
    here = Path.cwd()
    if here.name != LABEL or here.parent.name != "source-check":
        parser.error("必须从本轮部署目录运行")
    os.chdir(here.parents[2])
    for key in ("DATABASE_URL", "TEST_DATABASE_URL"):
        os.environ.pop(key, None)
    print(clock(), "检查采样时窗", D)
    try:
        if dispatch():
            review()
    finally:
        # 当前轮次出错时保留原件，未来时点仍可继续。末轮出错也不能跨年再触发。
        if clock() >= TIMES[-1]:
            retire()


if __name__ == "__main__":
    main()

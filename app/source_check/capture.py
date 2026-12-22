"""串行实测与本机证据。仅在显式联网时加载 AKShare。"""
import hashlib
import inspect
import json
import os
import platform
import re
import signal
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from .plan import SOURCES
from .official import DIRECT

ROOT = Path("data/source-check")
ZONE = ZoneInfo("Asia/Shanghai")


def now():
    """返回可区分不同观测轮次的上海时间。"""
    return datetime.now(ZONE).isoformat(timespec="seconds")


def encode(value):
    """稳定序列化可复验字段，拒绝非有限 JSON 数值。"""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()


def sha(data):
    """计算原始字节的完整性校验值。"""
    return hashlib.sha256(data).hexdigest()


def timeout(signum, frame):
    """中止当前 SDK 调用，避免无期限等待。"""
    raise TimeoutError("deadline")


def fetch(name, args):
    """只调用计划白名单内的接口，保留业务转换前的表头与记录。"""
    import akshare as ak
    fn = DIRECT.get(name) or getattr(ak, SOURCES[name][1])
    old = signal.signal(signal.SIGALRM, timeout)
    try:
        signal.alarm(60)
        frame = fn(**args)
        if name in DIRECT:
            return frame
        table = json.loads(frame.to_json(orient="split", index=False, date_format="iso",
                                         force_ascii=False, double_precision=15))
        return table
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old)


def failure(exc):
    """只记录异常分类，不输出可能含请求头、口令或本机路径的异常正文。"""
    msg = (type(exc).__name__ + " " + str(exc)).lower()
    # SSL 错误的端口、内存地址等数字可能带有 403，不能当 HTTP 状态。
    status = getattr(getattr(exc, "response", None), "status_code", None)
    if "sslerror" in msg or "certificate_verify_failed" in msg:
        return "TLS 失败"
    match = re.search(r"(?:^|\s)(401|403|429)(?:$|\s|:)", msg)
    if status is None and match:
        status = int(match[1])
    if status == 429 or any(x in msg for x in ("ratelimit", "限流", "too many requests")):
        return "限流"
    if status in (401, 403) or any(x in msg for x in ("验证码", "登录", "付费", "captcha", "login", "forbidden")):
        return "拒绝访问"
    if isinstance(exc, TimeoutError) or "timeout" in msg or "timed out" in msg:
        return "超时"
    if any(x in msg for x in ("connection", "proxy", "ssl", "network", "dns")):
        return "网络失败"
    return "解析或接口异常"


def collect(plan, folder, request=fetch, sleep=time.sleep):
    """按计划串行取证并返回实际调用次数，重试也计入预算。

    folder 必须是未使用的新目录。每次请求保存开始时间、状态、耗时及可用的原表。
    现场轮次可指定带时区的 deadline，节流或退避后重新检查，超时则保留未测项。
    例如 10:10:01 已超过第一轮窗口，不再启动请求。中断时不覆盖旧证据。
    """
    if not 1 <= plan["budget"] <= 120:
        raise ValueError("预算应在 1 至 120 之间")
    folder.mkdir(parents=True, mode=0o700, exist_ok=False)
    manifest = dict(plan=plan, python=platform.python_version(), started=now(),
                    records=[], live=request is fetch, interfaces={})
    if request is fetch:
        import akshare as ak
        manifest.update(akshare=ak.__version__)
        for key, (provider, name) in SOURCES.items():
            fn = DIRECT.get(key) or getattr(ak, name, None)
            manifest["interfaces"][key] = [provider, name, str(inspect.signature(fn)) if fn else None]
    stopped, seen = set(plan.get("hold", [])), set()
    attempts = 0
    for name, args in plan["calls"]:
        provider = SOURCES[name][0]
        key = encode([name, args])
        if key in seen:
            continue
        seen.add(key)
        for retry in range(2):
            entry = dict(name=name, args=args, provider=provider, retry=retry)
            manifest["records"].append(entry)
            if plan.get("only") and name not in plan["only"]:
                entry["status"] = "非补测项"
                break
            if attempts >= plan["budget"] or provider in stopped:
                entry["status"] = "预算未测" if attempts >= plan["budget"] else "停源未测"
                break
            if attempts:
                sleep(10 if retry else 2)
            # 退避可能跨过采样窗口，超窗不能拿稍后的数据冒充原时点。
            if plan.get("deadline") and datetime.now(ZONE) > datetime.fromisoformat(plan["deadline"]):
                entry["status"] = "超窗未测"
                break
            attempts += 1
            entry.update(id=attempts, observed=now())
            start = time.monotonic()
            try:
                table = request(name, args)
            except Exception as exc:
                entry.update(status=failure(exc), error=type(exc).__name__)
            else:
                # 只保存原表，禁止记录传输层请求头和会话信息。
                raw = encode(table)
                if (any(re.search(r"(?i)cookie|authorization|password|token|secret", str(k))
                        for k in table.get("columns", [])) or
                        re.search(rb'(?i)(cookie|authorization|password|token|secret)\s*["\x27]?\s*[:=]', raw)):
                    entry["status"] = "敏感字段"
                else:
                    (folder / f"{attempts}.json").write_bytes(raw)
                    entry.update(status="有表" if table["data"] else "空表",
                                 count=len(table["data"]), sha256=sha(raw))
            entry.update(seconds=round(time.monotonic() - start, 3), finished=now())
            with (folder / "journal.jsonl").open("ab") as log:
                log.write(encode(entry) + b"\n")
            if entry["status"] in ("限流", "拒绝访问", "敏感字段"):
                stopped.add(provider)
            if entry["status"] != "超时":
                break
    data = encode(dict(manifest, attempts=attempts))
    (folder / "manifest.json").write_bytes(data)
    (folder / "manifest.sha256").write_text(sha(data))
    return attempts


def read_batch(folder):
    """重算摘要并核对请求归属、样本序号和行数，损坏时禁止出具结论。"""
    body = (folder / "manifest.json").read_bytes()
    if sha(body) != (folder / "manifest.sha256").read_text():
        raise ValueError("清单损坏")
    batch = json.loads(body)
    ids = [r["id"] for r in batch["records"] if "id" in r]
    if ids != list(range(1, batch["attempts"] + 1)):
        raise ValueError("调用序号不连续")
    journal = folder / "journal.jsonl"
    logged = list(map(json.loads, journal.read_bytes().splitlines())) if journal.exists() else []
    if logged != [r for r in batch["records"] if "id" in r]:
        raise ValueError("请求日志不一致")
    for entry in batch["records"]:
        if entry["provider"] != SOURCES[entry["name"]][0]:
            raise ValueError("提供方不符")
        if ("sha256" in entry) != (entry["status"] in ("有表", "空表")):
            raise ValueError("缺少原表摘要")
        if [entry["name"], entry["args"]] not in batch["plan"]["calls"]:
            raise ValueError("未登记请求")
        if "sha256" in entry:
            raw = (folder / f"{int(entry['id'])}.json").read_bytes()
            table = json.loads(raw)
            if sha(raw) != entry["sha256"] or len(table["data"]) != entry["count"]:
                raise ValueError("原表校验失败")
            entry["table"] = table
    return batch

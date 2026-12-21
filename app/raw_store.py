"""原始响应落盘：文件 + 来源与校验摘要，保证可重放。"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from . import config


def _safe_name(s: str) -> str:
    """将原始数据目录名中的非常规字符替换为下划线。"""
    return "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in s)


def save_raw(job: str, code: str | None, batch_id: str, payload, source: str) -> tuple[Path, str, int]:
    """保存原始响应为 JSON。返回 (path, sha256, rows)。rows 为 None 时记 0。"""
    config.ensure_dirs()
    d = config.RAW_DIR / job / _safe_name(code or "_all")
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{batch_id}.json"
    body = json.dumps({"source": source, "fetched_at": batch_id, "payload": payload}, ensure_ascii=False, default=str)
    path.write_text(body, encoding="utf-8")
    sha = hashlib.sha256(body.encode("utf-8")).hexdigest()
    rows = 0
    if isinstance(payload, list):
        rows = len(payload)
    elif isinstance(payload, dict):
        rows = len(payload.get("data", payload)) if isinstance(payload.get("data"), (list, dict)) else 1
    return path, sha, rows


def prune_raw(job: str, keep_days: int = 30) -> int:
    """清理超过 keep_days 天的原始文件，避免无限增长。返回删除数。"""
    import time
    d = config.RAW_DIR / job
    if not d.exists():
        return 0
    cutoff = time.time() - keep_days * 86400
    n = 0
    for sub in d.iterdir():
        if not sub.is_dir():
            continue
        for f in sub.iterdir():
            if f.is_file() and f.stat().st_mtime < cutoff:
                f.unlink()
                n += 1
    return n

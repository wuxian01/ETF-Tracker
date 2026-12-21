"""入库前校验：所属日期、列、单位、缺失与突变。校验不通过的行不写入，不以零填充。"""
from __future__ import annotations

from datetime import date


def check_bars(bars: list[dict], kind: str = "1d") -> dict:
    """返回 {ok: [...], rejected: [{ts, reason}]}。
    规则：
    - 必填字段缺失或非正 → 拒绝（价格 ≤0、成交量 <0、成交额 <0）
    - high < max(open, close) 或 low > min(open, close) → 价格一致性错误，拒绝
    - 成交量额均为正时，成交额 / (手数 × 100) 与收盘价偏离超过 50% → 单位可疑，拒绝
    - 日线日期不得晚于今天
    """
    ok, rejected = [], []
    today = date.today().isoformat()
    for b in bars:
        reason = None
        o, h, l, c = b.get("open"), b.get("high"), b.get("low"), b.get("close")
        v, a = b.get("volume"), b.get("amount")
        if None in (o, h, l, c) or min(o, h, l, c) <= 0:
            reason = "价格缺失或非正"
        elif h < max(o, c) - 1e-9 or l > min(o, c) + 1e-9:
            reason = "价格一致性错误"
        elif v is not None and v < 0 or a is not None and a < 0:
            reason = "成交量额为负"
        elif kind == "1d" and b["ts"][:10] > today:
            reason = "日期晚于今天"
        elif v and a and c and v > 0:
            ratio = a / (v * 100)  # v 为手，1 手 = 100 份
            if ratio > c * 1.5 or ratio < c * 0.5:
                reason = f"量额单位可疑(vwap={ratio:.3f} vs close={c:.3f})"
        if reason:
            rejected.append({"ts": b.get("ts"), "reason": reason})
        else:
            ok.append(b)
    return {"ok": ok, "rejected": rejected}


def check_shares(rows: list[tuple[str, dict]]) -> dict:
    """按代码拆分合格份额与拒绝原因，拒绝缺失、非正份额和未来日期。"""
    ok, rejected = [], []
    today = date.today().isoformat()
    for code, r in rows:
        if r.get("shares") is None or r["shares"] <= 0:
            rejected.append({"code": code, "reason": "份额缺失或非正"})
        elif r.get("trade_date", "") > today:
            rejected.append({"code": code, "reason": "日期晚于今天"})
        else:
            ok.append((code, r))
    return {"ok": ok, "rejected": rejected}


def check_navs(rows: list[dict]) -> dict:
    """拒绝缺失、非正或日期在未来的净值，分别返回合格行与拒绝原因。"""
    ok, rejected = [], []
    today = date.today().isoformat()
    for r in rows:
        if r.get("nav") is None or r["nav"] <= 0:
            rejected.append({"trade_date": r.get("trade_date"), "reason": "净值缺失或非正"})
        elif r.get("trade_date", "") > today:
            rejected.append({"trade_date": r.get("trade_date"), "reason": "日期晚于今天"})
        else:
            ok.append(r)
    return {"ok": ok, "rejected": rejected}


def detect_jump(prev: float | None, cur: float | None, threshold: float = 0.5) -> bool:
    """份额/净值单日突变检测：变动超过 threshold（默认 50%）视为可疑，需人工复核。"""
    if prev is None or cur is None or prev <= 0:
        return False
    return abs(cur / prev - 1) > threshold

"""离线验证实测工具，测试夹具不计入上游覆盖。"""
import json
import socket
from unittest.mock import Mock

import pytest

from app.source_check import capture
from app.source_check.__main__ import main
from app.source_check.plan import ANCHORS, CODES, CORE, D, DAYS, T, preview, spans
from app.source_check.normalize import (compare, eligibility, inspect_window, normalize,
                                        symbol, visibility)
from app.source_check.report import extra, matrix, report_state, summarize, timing


def test_isolation(monkeypatch, capsys):
    """无数据库、禁网时仍能预览，遗漏显式开关不会联网。"""
    import psycopg
    trap = Mock(side_effect=AssertionError)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(psycopg, "connect", trap)
    monkeypatch.setattr(socket.socket, "connect", trap)
    assert main([]) == 0
    p = json.loads(capsys.readouterr().out)
    assert len(p["core"]) == 12 and len(p["extra"]) == 4
    with pytest.raises(SystemExit):
        main(["run", "--batch", "offline"])
    trap.assert_not_called()


def test_limits(tmp_path):
    """模拟超时、限流、登录和重复请求，验证间隔与预算包含重试。"""
    path = tmp_path / "batch"
    sleep = Mock()
    req = Mock(side_effect=[TimeoutError(), ValueError("429"), ValueError("登录"), OSError("secret")])
    calls = [(k, {}) for k in ["em", "em", "minute", "sh", "sz", "nav"]]
    assert capture.collect(dict(budget=4, calls=calls), path, req, sleep) == 4
    assert [c.args[0] for c in sleep.call_args_list] == [10, 2, 2]
    rows = capture.read_batch(path)["records"]
    assert [r["status"] for r in rows] == ["超时", "限流", "停源未测", "拒绝访问", "解析或接口异常", "预算未测"]
    assert "secret" not in str(rows)


def test_evidence(tmp_path):
    """同名批次、篡改、缺失和含凭据的响应不能成为有效证据。"""
    path = tmp_path / "batch"
    p = dict(budget=2, calls=[("sh", {}), ("sz", {})])
    req = Mock(side_effect=[dict(columns=["x"], data=[[1]]), dict(data=[["token=secret"]])])
    capture.collect(p, path, req, Mock())
    assert not capture.read_batch(path)["live"]
    assert not (path / "2.json").exists()
    with pytest.raises(FileExistsError):
        capture.collect(p, path, req)
    sample = path / "1.json"
    sample.write_text('{"data":[[2]]}')
    with pytest.raises(ValueError):
        capture.read_batch(path)
    sample.unlink()
    with pytest.raises(FileNotFoundError):
        capture.read_batch(path)
    (path / "manifest.json").write_text("{}")
    with pytest.raises(ValueError):
        capture.read_batch(path)


def sample(name, data, fields="基金代码 日期 基金份额", status="有表"):
    """生成带时间的合成 SDK 表，仅供禁网测试使用。"""
    return dict(name=name, args={}, provider=name, observed=T + "T20:00:00+08:00",
                status=status, table=dict(columns=fields.split(), data=data))


def test_identity_and_dates():
    """逐行过滤市场和目标代码，缺目标、无所属日及失败不能隐式降级。"""
    assert symbol(300) == "000300" and symbol("sh510300") == "510300"
    assert symbol("sh159919") is None
    e = sample("sz", [["159915", T, 42], ["sz159919", DAYS[0], None]])
    assert inspect_window(e, "159919", DAYS)["status"][DAYS[0]] == "空字段"
    assert inspect_window(e, "159919", [T])["status"][T] == "错日"
    assert inspect_window(e, "510050", [T])["status"][T] == "缺目标代码"
    e["name"] = "snapshot"
    assert inspect_window(e, "159915", [T])["status"][T] == "日期未知"
    e = sample("sh", [["510050", T, 5]], "基金代码 统计日期 基金份额")
    assert inspect_window(e, "510050", [T])["values"][T] == {"份": "5"}
    for name, reason in [("sina", "超时"), ("em", "限流")]:
        assert inspect_window(sample(name, [], status=reason), "510050", DAYS)["status"][T] == reason


def test_depth_and_coverage():
    """长窗空与旧日有效可并存，截断、重复键、休市和未上市分别统计。"""
    assert spans(T)[-2:] == ["2026-06-21", "2026-06-22"]
    c, early = "159919", ANCHORS[-1]
    assert inspect_window(sample("sz", [], status="空表"), c, DAYS)["coverage"] == [0, 5]
    e = sample("sz", [[c, early, 1], [c, T, 2]])
    assert inspect_window(e, c, ANCHORS)["earliest"] == early
    w = inspect_window(e, c, DAYS)
    assert w["actual"] == [early, T] and w["coverage"] == [1, 5]
    assert w["status"][DAYS[1]] == "缺日或截断"
    e["table"]["data"].append([c, T, 3])
    assert inspect_window(e, c, DAYS)["status"][T] == "重复异值"
    controls = ["2004-12-01", "2026-12-20"]
    assert inspect_window(e, c, controls)["coverage"] is None
    assert [eligibility(c, d) for d in controls] == ["未上市", "休市"]
    assert eligibility(c, T, True) == "停牌不适用"
    assert eligibility(c, "2015-01-06") == "待核实"
    full = sample("sina", [[early], [T]], "date")
    full["args"] = {"symbol": "sz159919"}
    assert inspect_window(full, c, [T])["actual"] == [early, T]


def test_observations():
    """只有可比的未披露与后续可见才定区间，超时及首次可见不推断发布时间。"""
    assert visibility([("a", "超时")])["by"] is None
    assert visibility([("a", "超时"), ("b", "有效")])["after"] is None
    assert visibility([("a", "有效")])["by"] == "a"
    assert visibility([("a", "未披露"), ("b", "有效")]) == dict(after="a", by="b", published=None)


def test_units_and_precision():
    """两种成交量假设均需校验，不同复权、累计值、短交集和同源不通过。"""
    row = dict(open=2, close=2, high=3, low=1, volume=100, amount=200)
    x = normalize("sina", row, {})
    assert x["value"]["手"] == "1.00" and x["vwap"] == ["2", "0.02"]
    assert normalize("sina", dict(row, volume=1), {})["reason"] == "单位待核实"
    assert "reason" in normalize("sina", row, {"adjust": "qfq"})
    assert "reason" in normalize("nav", {"累计净值": 1}, {})
    a = dict(provider="甲", values={d: {"元/份": "1"} for d in DAYS})
    b = dict(provider="乙", values={d: {"元/份": "1.01"} for d in DAYS[:3]})
    assert not compare(a, b)["candidate"]
    step = {"元/份": (".01", ".01")}
    assert compare(a, b, step)["candidate"]
    assert not compare(a, dict(b, provider="甲"), step)["candidate"]
    b["values"].pop(DAYS[0])
    assert not compare(a, b, step)["candidate"]


def test_extensions_and_gate(tmp_path, monkeypatch, capsys):
    """缺时点、缺分钟、只有目录、未列名、缺一格及损坏证据不得形成完整结论。"""
    c = CODES[0]
    assert extra(sample("quote", [[c]], "代码"), c, T)["ticks"][0]["time"] == "未知"
    e = sample("minute", [[c, T + " 09:31:00"]], "代码 时间")
    assert len(extra(e, c, T)["missing"]) == 239
    assert report_state() == "正文未核实" and report_state(True) == "该表未披露"
    entries = [dict(group="recent", code=x, kind=k, live=True, name=k, provider=k,
                    ref="ex/1", values={T: {"份": "1"}}, status={}) for x in CODES for k in CORE]
    assert sum(bool(r["valid"]) for r in matrix(entries[:-1]).values()) == 11
    entries[0]["live"] = False
    assert sum(bool(r["valid"]) for r in matrix(entries).values()) == 11
    assert "extra" in summarize({})["pending"]
    monkeypatch.chdir(tmp_path)
    path = capture.ROOT / "fake"
    capture.collect(preview("recent", T), path, Mock(return_value=dict(columns=[], data=[])), Mock())
    assert main(["replay", "--batch", "fake"]) == 1
    assert len(json.loads(capsys.readouterr().out)["missing"]) == 12
    (path / "1.json").unlink()
    assert main(["replay", "--batch", "fake"]) == 2


def test_clocks():
    """模拟同轮重复与五分钟后独立观测，仅后者满足双采样，防止重复计数。"""
    b = dict(live=True, plan=preview("intraday", D),
             records=[dict(retry=0, status="有表", observed=D + "T10:00:00+08:00")])
    assert not timing({"a": b})["pair"]
    later = dict(b, records=[dict(retry=0, status="有表", observed=D + "T10:05:00+08:00")])
    assert timing({"a": b, "b": later})["pair"]


def test_official_and_stops(tmp_path, monkeypatch):
    """同源原表保留精确万份，管理人按列选择单位净值，跨批次停源仍可补测。"""
    from app.source_check import official

    e = sample("sse", [["510300", T, "5993238.77"]], "SEC_CODE STAT_DATE TOT_VOL")
    assert inspect_window(e, "510300", [T])["values"][T] == {"份": "59932387700.00"}
    html = ("<table><tr><th>日期</th><th>份额净值</th><th>累计净值</th></tr>"
            "<tr><td>2026-12-21</td><td>1.28</td><td>8.2</td></tr></table>")
    monkeypatch.setattr(official.httpx, "get", Mock(return_value=Mock(content=html.encode())))
    table = official.manager_table("159919")
    entry = dict(e, name="js", table=table, args={"fund": "159919"})
    assert inspect_window(entry, "159919", [T])["values"][T] == {"元/份": "1.28"}
    p = dict(preview("recent", T), hold=["东财行情"], only=["sz", "em"])
    path = tmp_path / "hold"
    assert capture.collect(p, path, Mock(return_value=dict(columns=[], data=[])), Mock()) == 1
    assert capture.failure(Exception("SSLError id 403")) == "TLS 失败"
    assert capture.failure(Exception("HTTP 403: Forbidden")) == "拒绝访问"
    assert capture.failure(Exception("Push2RateLimitError")) == "限流"


def test_realistic_span_and_comparison():
    """验证 125 日分母、单日补齐和同一提供者多入口不算独立备源。"""
    from app.source_check.normalize import SPAN_DAYS
    from app.source_check.report import window

    assert len(SPAN_DAYS) == 125
    e = sample("sz", [["159919", T, 350]])
    e["args"] = dict(start_date="20260621", end_date="20261221")
    w = inspect_window(e, "159919", *window(e, "span", T))
    assert w["coverage"] == [1, 125]
    first = dict(w, group="span", live=True, ref="s/1")
    other = dict(first, group="official", name="szse", ref="o/6")
    result = matrix([first, other])["159919/份额"]
    assert result["valid"] == [T] and not result["candidates"]
    assert result["comparisons"]["sz/szse"]["differences"][0]["delta"] == "0"
    other["values"] = {T: {"份": "349"}}
    assert not matrix([first, other])["159919/份额"]["valid"]


def test_full_minutes():
    """全天时段完整时给出两种量纲合计，缺少一分钟则不输出合计。"""
    slots = [f"{m // 60:02}:{m % 60:02}" for start in (570, 780)
             for m in range(start + 1, start + 121)]
    e = sample("minute", [["510300", T + " " + s, 1, 400] for s in slots],
               "代码 时间 成交量 成交额")
    assert extra(e, "510300", T)["totals"]["as_lots"] == "240"
    e["table"]["data"].pop()
    assert "totals" not in extra(e, "510300", T)


def test_index_and_integrity(tmp_path):
    """指数仅按完整代码采集收盘点数，日志被替换时阻断整个批次。"""
    e = sample("cs", [["000300", T, 4000], ["000016", T, 2900]], "指数代码 日期 收盘")
    assert inspect_window(e, "000300", [T])["values"][T] == {"点": "4000"}
    path = tmp_path / "log"
    capture.collect(dict(budget=1, calls=[("cs", {})]), path, Mock(return_value=e["table"]), Mock())
    (path / "journal.jsonl").write_text("{}\n")
    with pytest.raises(ValueError, match="日志"):
        capture.read_batch(path)


def test_blind_replay(tmp_path, monkeypatch, capsys):
    """禁用数据库与网络后，同一组证据重复重放得到相同缺口，不能作为真实数据通过。"""
    import psycopg
    monkeypatch.chdir(tmp_path)
    for key in ("DATABASE_URL", "TEST_DATABASE_URL"):
        monkeypatch.delenv(key, raising=False)
    trap = Mock(side_effect=AssertionError)
    monkeypatch.setattr(socket.socket, "connect", trap)
    monkeypatch.setattr(psycopg, "connect", trap)
    capture.collect(preview("official", T), capture.ROOT / "trial",
                    Mock(return_value=dict(columns=[], data=[])), Mock())
    args = ["replay", "--batch", "trial"]
    assert main(args) == 1
    left = capsys.readouterr().out
    assert main(args) == 1 and left == capsys.readouterr().out
    assert len(json.loads(left)["missing"]) == 12
    trap.assert_not_called()

"""使用虚拟时间、临时目录和模拟请求验证五轮调度，禁止影响真实用户代理。"""
import plistlib
from datetime import timedelta
from unittest.mock import Mock

import pytest

from app.source_check import capture
from app.source_check import launchd as job
from app.source_check.plan import D, NEXT, preview
from app.source_check.report import extra, timing


def test_schedule_and_cleanup(tmp_path, monkeypatch):
    """在临时目录生成一次配置并模拟卸载，验证日期、隔离、重装保护与清理边界。"""
    monkeypatch.chdir(tmp_path)
    plist = tmp_path / "test.plist"
    monkeypatch.setattr(job, "PLIST", plist)
    installed = job.prepare()
    conf = plistlib.loads(installed.read_bytes())
    assert conf["ProgramArguments"][:2] == ["/usr/bin/env", "-i"]
    assert conf["ProgramArguments"][-2:] == ["run", "--live"]
    alarms = conf["StartCalendarInterval"]
    assert [(t["Day"], t["Hour"], t["Minute"]) for t in alarms] == [
        (23, 10, 0), (23, 10, 5), (23, 15, 30), (23, 20, 0), (24, 9, 0), (24, 9, 11)]
    assert all(t["Month"] == 12 for t in alarms)
    with pytest.raises(FileExistsError):
        job.prepare()

    # 用户改过配置必须保留，只有自己的原样副本才允许移除。
    unload = Mock()
    monkeypatch.setattr(job.subprocess, "run", unload)
    plist.write_bytes(b"changed")
    with pytest.raises(RuntimeError):
        job.retire()
    unload.assert_not_called()
    plist.write_bytes(installed.read_bytes())
    job.retire()
    assert not plist.exists() and installed.exists()
    assert unload.call_args.args[0][1] == "bootout"


def test_five_rounds(tmp_path, monkeypatch):
    """模拟五次触发及重复唤醒，检查盘中间隔、次日归属和批次不可覆盖。

    首轮在 10:01 结束，10:05 触发时须等待至少 60 秒。末轮完成才允许退出。
    所有文件写入临时目录，模拟数据不能计入真实样本。
    """
    monkeypatch.chdir(tmp_path)
    clock = Mock(return_value=job.TIMES[0] - timedelta(hours=1))
    monkeypatch.setattr(job, "clock", clock)
    # 同步冻结采集器截止时钟，确保实验日期过后执行回归也不会误判超窗。
    fake_date = Mock(wraps=job.datetime)
    fake_date.now = clock
    monkeypatch.setattr(capture, "datetime", fake_date)
    pause = Mock()
    monkeypatch.setattr(job.time, "sleep", pause)

    def sample(plan, path):
        """模拟 SDK 返回空表并写入当前计划，使用夹具保留采集器的真实目录约束。"""
        # 注入请求函数会把批次显式标为非现场数据。
        return capture.collect(plan, path, Mock(return_value=dict(columns=[], data=[])), Mock())

    monkeypatch.setattr(job, "collect", sample)
    monkeypatch.setattr(capture, "now", Mock(return_value=(job.TIMES[0] + timedelta(minutes=1)).isoformat()))
    assert not job.dispatch() and not job.ROOT.exists()
    for i, instant in enumerate(job.TIMES):
        clock.return_value = instant
        assert job.dispatch() == (i == 4)
        batch = capture.read_batch(job.ROOT / job.BATCHES[i])
        assert batch["plan"]["day"] == D and not batch["live"]
        assert batch["attempts"] == (6 if i < 2 else 15)
        assert job.dispatch() == (i == 4)
    pause.assert_called_once_with(61)
    assert job.TIMES[-1].date().isoformat() == NEXT
    assert len(list(job.ROOT.iterdir())) == 5


def test_missed_and_deadline(tmp_path, monkeypatch):
    """错过全程不补发，单个请求退避越过截止时也不能继续访问上游。"""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(job, "clock", Mock(return_value=job.TIMES[-1] + timedelta(hours=1)))
    assert job.dispatch() and not job.ROOT.exists()
    request = Mock(side_effect=AssertionError)
    plan = dict(preview("close", D), deadline="2000-01-01T09:10:00+08:00")
    assert capture.collect(plan, tmp_path / "late", request, Mock()) == 0
    request.assert_not_called()
    assert all(r["status"] == "超窗未测" for r in capture.read_batch(tmp_path / "late")["records"])


def test_timing_and_partial_session():
    """五个真实窗口必须分开，整轮失败或次晨错日不得通过，未来分钟不算缺口。"""
    batches = {}
    for i, t in enumerate(job.TIMES):
        batches[str(i)] = dict(live=True, plan=preview("intraday" if i < 2 else "close", D),
                               records=[dict(retry=0, observed=t.isoformat(), status="有表")])
    assert timing(batches)["complete"]
    batches["4"]["plan"]["day"] = NEXT
    assert not timing(batches)["complete"]
    batches["4"]["plan"]["day"] = D
    batches["4"]["records"][0]["status"] = "超时"
    assert not timing(batches)["complete"]

    entry = dict(name="minute", args={"symbol": "510300"}, observed=job.TIMES[0].isoformat(),
                 table=dict(columns=["时间", "成交量", "成交额"], data=[[D + " 09:31:00", 5, 2000]]))
    result = extra(entry, "510300", D)
    assert len(result["missing"]) == 29 and result["missing"][-1] == "10:00"
    assert "totals" not in result


def test_review_failure_still_stops(tmp_path, monkeypatch):
    """末轮复验异常也需执行清理，避免失败代理在下年相同月日重新采样。"""
    root = tmp_path / job.WORK
    root.mkdir(parents=True)
    monkeypatch.chdir(root)
    monkeypatch.setattr(job.sys, "argv", ["launchd", "run", "--live"])
    monkeypatch.setattr(job, "clock", Mock(return_value=job.TIMES[-1]))
    monkeypatch.setattr(job, "dispatch", Mock(return_value=True))
    monkeypatch.setattr(job, "review", Mock(side_effect=ValueError))
    monkeypatch.setenv("DATABASE_URL", "forbidden")
    monkeypatch.setenv("TEST_DATABASE_URL", "forbidden")
    stop = Mock()
    monkeypatch.setattr(job, "retire", stop)
    old = job.os.umask(0o077)
    try:
        with pytest.raises(ValueError):
            job.main()
        assert "DATABASE_URL" not in job.os.environ
        stop.assert_called_once()
    finally:
        job.os.umask(old)

"""核心不变量测试：幂等写入、净申赎计算、缺日留空、查询层单位一致。"""
from __future__ import annotations

from decimal import Decimal

import pytest

from app import writers
from app.flows import flow_summaries, window_sum
from app.ingest import validate


@pytest.fixture()
def conn(pg_engine):
    """提供含沪深两只样本基金的连接，用例结束后关闭连接。"""
    c = pg_engine.connect()
    writers.upsert_instruments(c, [
        {"code": "510300", "name": "沪深300ETF", "market": "SH", "index_name": "沪深300", "in_pool": 1},
        {"code": "159919", "name": "沪深300ETF嘉实", "market": "SZ", "index_name": "沪深300", "in_pool": 1},
    ])
    yield c
    c.close()


def test_upsert_bar_is_idempotent(conn):
    """验证同一行情键重复写入只保留一行。"""
    bar = {"ts": "2026-12-08", "open": 4.0, "high": 4.1, "low": 3.9, "close": 4.05,
           "volume": 1000.0, "amount": 405000.0}
    writers.upsert_bars(conn, "510300", "1d", [bar], source="test")
    writers.upsert_bars(conn, "510300", "1d", [bar], source="test")
    assert conn.exec_driver_sql("SELECT COUNT(*) FROM bar WHERE code='510300' AND freq='1d'").fetchone()[0] == 1

    writers.upsert_bars(conn, "510300", "1d", [dict(bar, close=4.06)], source="test")
    r = conn.exec_driver_sql("SELECT close FROM bar WHERE code='510300' AND freq='1d'").fetchone()
    assert r[0] == Decimal("4.06")
    assert conn.exec_driver_sql("SELECT COUNT(*) FROM bar WHERE code='510300'").fetchone()[0] == 1


def test_upsert_share_is_idempotent_and_null_rejected_by_validation(conn):
    """验证同源份额重复写入不增行，缺失份额被校验拒绝。"""
    row = {"trade_date": "2026-12-08", "shares": 1e10}
    writers.upsert_shares(conn, "510300", [row], source="sse", batch_id="t1")
    writers.upsert_shares(conn, "510300", [row], source="sse", batch_id="t2")
    assert conn.exec_driver_sql("SELECT COUNT(*) FROM share_daily WHERE code='510300'").fetchone()[0] == 1
    r = validate.check_shares([("510300", {"trade_date": "2026-12-09", "shares": None})])
    assert len(r["rejected"]) == 1


def test_window_sum_skips_missing_days():
    """验证窗口求和跳过空值并正确统计有效天数。"""
    assert window_sum([], 5) == {"value": None, "days": 0, "window": 5}
    assert window_sum([None] * 5, 5)["value"] is None
    assert window_sum([1, 2, None, 4], 5) == {"value": 7, "days": 3, "window": 5}


def test_flow_summaries_windows():
    """验证今日、昨日和多日窗口从序列末端按正确范围汇总。"""
    s = flow_summaries([1, 2, 3, None, 5])
    assert s["today"] == {"value": 5, "days": 1, "window": 1}
    assert s["yesterday"] == {"value": None, "days": 0, "window": 1}
    assert s["d5"] == {"value": 11, "days": 4, "window": 5}


def test_flow_leaves_gap_uncovered(conn):
    """缺日不得补零：两份额日之间存在交易日时，差额不能当作单日净申赎。"""
    from app.flows import compute_flow_for_code
    writers.upsert_calendar(conn, "SH", [(d, 1) for d in ("2026-12-04", "2026-12-07", "2026-12-08")])
    writers.upsert_shares(conn, "510300", [{"trade_date": "2026-12-04", "shares": 1e8}], "sse", "b1")
    writers.upsert_shares(conn, "510300", [{"trade_date": "2026-12-08", "shares": 1.1e8}], "sse", "b2")
    writers.upsert_navs(conn, "510300", [{"trade_date": "2026-12-08", "nav": 2.0}], "eastmoney", "b2")
    out = compute_flow_for_code(conn, "510300")
    assert out[0]["cover"] == 0  # 首日无基期
    assert out[1]["cover"] == 0 and out[1]["flow"] is None  # 中间有 12-07 交易日，不跨缺口

    writers.upsert_shares(conn, "510300", [{"trade_date": "2026-12-07", "shares": 1.05e8}], "sse", "b3")
    writers.upsert_navs(conn, "510300", [{"trade_date": "2026-12-07", "nav": 2.0}], "eastmoney", "b3")
    out2 = compute_flow_for_code(conn, "510300")
    assert out2[1]["cover"] == 1 and out2[1]["flow"] == 10_000_000
    assert out2[2]["cover"] == 1 and out2[2]["flow"] == 10_000_000


def test_check_bars_rejects_unit_error_and_future_date():
    """验证行情校验能识别成交量单位错误与未来日期。"""
    good = {"ts": "2026-12-08", "open": 4.06, "high": 4.1, "low": 4.045, "close": 4.088,
            "volume": 8590663.04, "amount": 3503951965}
    assert len(validate.check_bars([good])["ok"]) == 1
    bad_unit = dict(good, volume=859066304)  # 忘记份→手，vwap 变成 0.04
    r = validate.check_bars([bad_unit])
    assert len(r["rejected"]) == 1 and "单位可疑" in r["rejected"][0]["reason"]
    bad_date = dict(good, ts="2099-01-01")
    assert validate.check_bars([bad_date])["rejected"][0]["reason"] == "日期晚于今天"


def test_query_units_are_consistent(conn):
    """API 层：序列与汇总值必须同为亿元；深市首日无基期留空。"""
    from app.api import queries
    writers.upsert_shares(conn, "159919", [{"trade_date": "2026-12-08", "shares": 1e10}], "szse", "b1")
    writers.upsert_navs(conn, "159919", [{"trade_date": "2026-12-08", "nav": 4.2}], "eastmoney", "b1")
    j = queries.flow(conn, "159919")
    assert all(v is None for v in j["flow"])
    assert j["today"] == {"value": None, "days": 0, "window": 1}
    assert j["d20"] == {"value": None, "days": 0, "window": 20}

    writers.upsert_calendar(conn, "SH", [(d, 1) for d in ("2026-12-07", "2026-12-08")])
    writers.upsert_shares(conn, "510300", [{"trade_date": "2026-12-07", "shares": 1e10}], "sse", "b1")
    writers.upsert_shares(conn, "510300", [{"trade_date": "2026-12-08", "shares": 1.02e10}], "sse", "b2")
    for d in ("2026-12-07", "2026-12-08"):
        writers.upsert_navs(conn, "510300", [{"trade_date": d, "nav": 4.0}], "eastmoney", "b2")
    from app.flows import recompute_flow
    recompute_flow(conn, ["510300"])
    j2 = queries.flow(conn, "510300")
    assert abs(j2["flow"][-1] - 8.0) < 1e-6
    assert abs(j2["today"]["value"] - j2["flow"][-1]) < 1e-6
    assert abs(j2["d20"]["value"] - sum(v for v in j2["flow"] if v is not None)) < 1e-6

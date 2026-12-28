"""分析验收常量与冻结夹具，结果可用整数份额和元手工复算。"""
from copy import deepcopy

from app.backfill.plan import dates
from tests.test_query_statistics import fixture

START = "2025-12-30"
END = "2026-01-03"
FIRST = "2025-12-30"
SECOND = "2025-12-31"
THIRD = "2026-01-02"
BASE = "2025-12-29"
CODE = "000001"


def history_fixture(count=4, old=False):
    """构造跨年冻结批次。首只 100×2 折算后为 110 份，当日净额 −270 元。

    次日净值缺失，第三日退出。第二只 +30，第三只零，第四只缺基期。
    首只指数等值原件合并，换指数当日两份点数冲突。旧格式保留缺少公告日的事件。
    """
    data = fixture(count, old)
    plan = data["plan"]
    mapping = {"2026-01-05": BASE, "2026-01-06": FIRST, "2026-01-07": THIRD, "510000": CODE}
    for row in [*plan["pool"], *plan["facts"], *data["values"], *data["events"]]:
        for key, value in row.items():
            if isinstance(value, str):
                row[key] = mapping.get(value, value)
    plan.update(start=START, end=END, full_codes=[mapping.get(c,c) for c in plan["full_codes"]])
    axis = {d: "open" for d in (BASE, FIRST, SECOND, THIRD)}
    axis.update({"2026-01-01": "closed", END: "closed"})
    plan["calendar"] = {"SH": axis}
    if not old:
        plan["calendar_base"] = {"SH": dict(axis)}
    for row in data["values"]:
        if row["code"] == CODE and row["day"] == FIRST and row["kind"] == "份额":
            row["value"] = "110"
        if row["code"] == CODE and row["day"] == FIRST and row["kind"] == "日线" and not old:
            row["amount"] = "12.34567890123456789"
    # 次日只有部分基金有可比份额，给覆盖加权和期末留空提供独立样本。
    data["values"].append(dict(code="510001", day=SECOND, kind="份额", value="95", digest="样本", batch="2"))
    def link(code, start, end=None, visible=BASE):
        """登记带生效边界和可见日的映射，未来冲突不能改变过去行。"""
        return dict(kind="index", code=CODE, value=code, start=start, end=end, visible=visible, source="样本")
    plan["facts"] += [link("000300", BASE, SECOND), link("399006", SECOND),
                      link("000016", BASE, visible="2026-01-05")]
    def observation(code, day, points, digest, source):
        """创建已核验指数原件索引，证据只是纯文本位置。"""
        return dict(task=dict(source=source, codes=[code], days=[day]), state="done",
                    digest=digest, points={day: points})
    data["requests"] = [] if old else [
        observation("000300", FIRST, "1234.56", "=中文原件", "cs"),
        observation("000300", FIRST, "1234.560", "等值原件", "cs"),
        observation("399006", SECOND, "2000", "冲突甲", "cni"),
        observation("399006", SECOND, "2001", "冲突乙", "cni"),
    ]
    return data


def monthly_fixtures():
    """两个互补月内批次不应自动拼成跨年宽区间。"""
    data = history_fixture()
    jan = deepcopy(data)
    data["plan"]["end"] = SECOND
    jan["plan"]["start"] = "2026-01-01"
    return data, jan


def long_fixture(count=23, days=1830):
    """复制可信开市轴以命中周期视图的自然日上限，数值仍来自小样本。"""
    from datetime import date, timedelta
    data = history_fixture(count)
    end = date.fromisoformat(END)
    start = str(end - timedelta(days=days - 1))
    plan = data["plan"]
    plan["start"] = start
    axis = {day:"open" for day in dates(start, END)}
    plan["calendar"] = {"SH":axis}
    plan["calendar_base"] = {"SH":dict(axis)}
    return data

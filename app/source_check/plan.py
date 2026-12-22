"""按公开交易日和上市资料固定实测样本。日期以北京时间为准。"""
from datetime import date, timedelta
from calendar import monthrange

CODES = ("510300", "510050", "159919", "159915")
INDEX = {"000300": "沪深300", "000016": "上证50", "399006": "创业板指"}
CORE = ("份额", "日线", "净值")
T = "2026-12-21"
# 历史基准 T 不动。换观测日时同时核对前一开市日和次一开市日，不能用自然日加减。
PREVIOUS, D, NEXT = "2026-12-22", "2026-12-23", "2026-12-24"
SLOTS = (D + "T10:00", D + "T10:05", D + "T15:30", D + "T20:00", NEXT + "T09:00")
DAYS = ("2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18", T)
# 历史探针使用短窗口，避免误把区间长度限制当成源的存续期。
ANCHORS = ("2026-11-20", "2026-06-18", "2026-05-21", "2025-12-19",
           "2023-01-03", "2015-01-05")
GROUPS = ("recent", "span", "depth", "controls", "extra", "intraday", "close", "official", "boundary")
SOURCES = {
    "hx": ("华夏基金", "manager_table"),
    "js": ("嘉实基金", "manager_table"),
    "sse": ("上交所", "sse_table"),
    "szse": ("深交所", "szse_table"),
    "cs": ("中证指数", "index_hist_csindex"),
    "cni": ("国证指数", "index_hist_cni"),
    "calendar": ("新浪", "calendar_trade_date_hist_sina"),
    "sh": ("上交所", "fund_etf_scale_sse"),
    "sz": ("深交所", "fund_scale_daily_szse"),
    "snapshot": ("深交所", "fund_etf_scale_szse"),
    "sina": ("新浪", "fund_etf_hist_sina"),
    "em": ("东财行情", "fund_etf_hist_em"),
    "nav": ("天天基金", "fund_exchange_nav_hist_em"),
    "ths": ("同花顺", "fund_etf_spot_ths"),
    "minute": ("东财行情", "fund_etf_hist_min_em"),
    "index": ("东财行情", "index_zh_hist_em"),
    "spot": ("东财行情", "fund_etf_spot_em"),
    "quote": ("新浪", "fund_etf_category_sina"),
    "report": ("天天基金", "fund_announcement_report_em"),
}


def spans(end):
    """返回包含截止日的单日、周、月及自然月边界探针起点。"""
    d = date.fromisoformat(end)
    starts = [d - timedelta(days=k) for k in (0, 6, 30)]
    for months in (3, 6):
        year, m = divmod(d.year * 12 + d.month - 1 - months, 12)
        starts.append(date(year, m + 1, min(d.day, monthrange(year, m + 1)[1])))
    return [x.isoformat() for x in starts + [starts[-1] + timedelta(days=1)]]


def calls(group, day=T):
    """生成单轮调用。历史实验日期固定，盘中与盘后复查允许另指定观测日。"""
    if group == "boundary":
        # S/21 在 65,535 行处止于 8 月 14 日，追加相邻开市日验证截断。
        for d in ("20260813", "20260814"):
            yield "sz", dict(start_date=d, end_date=d, symbol="ETF")
        return
    if group == "official":
        for d in DAYS:
            yield "sse", dict(date_string=d.replace("-", ""))
        yield "szse", dict(start_date="20261215", end_date="20261221")
        for code in INDEX:
            name = "cni" if code == "399006" else "cs"
            yield name, dict(symbol=code, start_date="20261215", end_date="20261221")
        yield "hx", dict(fund="510050")
        yield "js", dict(fund="159919")
        return
    if group == "recent":
        yield "calendar", {}
        yield "snapshot", {}
    if group in ("recent", "close"):
        for d in DAYS if group == "recent" else [day]:
            yield "sh", dict(date=d.replace("-", ""))
            yield "ths", dict(date=d.replace("-", ""))
        for code in CODES:
            yield "sina", dict(symbol=("sh" if code.startswith("5") else "sz") + code)
    if group in ("extra", "intraday"):
        if group == "extra":
            for c in CODES:
                yield "report", dict(symbol=c)
            for code in INDEX:
                yield "index", dict(symbol=code, start_date="20261215", end_date="20261221")
        for code in CODES:
            yield "minute", dict(symbol=code, period="1", adjust="",
                                 start_date=day + " 09:30:00", end_date=day + " 15:00:00")
        yield "spot", {}
        yield "quote", {"symbol": "ETF基金"}
        return
    windows = {
        "recent": [(DAYS[0], T)], "close": [(day, day)],
        "depth": [(d, d) for d in ANCHORS],
        "controls": [("2026-12-20",) * 2, ("2004-12-01",) * 2],
        "span": [(d, T) for d in spans(T)],
    }
    for start, end in windows[group]:
        args = dict(start_date=start.replace("-", ""), end_date=end.replace("-", ""))
        if group in ("depth", "controls"):
            yield "sh", dict(date=args["start_date"])
        # SDK 标注深市不接受超过六个月的跨度，外侧负例不向其发请求。
        yield "sz", dict(args, symbol="ETF")
        for code in CODES:
            yield "nav", dict(args, fund=code)
            yield "em", dict(args, symbol=code, period="daily", adjust="")


def preview(group, day):
    """列出样本、批次和顶层调用预算，实际重试也占用预算。"""
    requests = list(calls(group, day))
    return dict(group=group, day=day, core=[[c, k] for c in CODES for k in CORE],
                extra=["指数", "分钟", "快照", "报告"], planned=len(requests),
                budget=120, calls=requests)

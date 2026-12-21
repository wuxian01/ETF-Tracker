"""同源复核交易所公开日表，保留上游原始单位和文本，避免 SDK 浮点换算。"""
from datetime import date
from io import BytesIO

import httpx


def download(url, params, referer):
    """请求一次公开报表，遇到重定向、授权限制或错误状态即交回批次处理。"""
    response = httpx.get(url, params=params, headers={"Referer": referer}, timeout=55)
    response.raise_for_status()
    if "text/html" in response.headers.get("content-type", ""):
        raise ValueError("登录或非报表响应")
    return response


def sse_table(date_string):
    """提取上海市场当日表，保留万份原值，避免解析到二进制浮点数。"""
    response = download(
        "https://query.sse.com.cn/commonQuery.do",
        {"sqlId": "COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L",
         "STAT_DATE": date.fromisoformat(date_string).isoformat(), "isPagination": "true",
         "pageHelp.pageSize": "10000", "pageHelp.pageNo": "1",
         "pageHelp.beginPage": "1", "pageHelp.cacheSize": "1", "pageHelp.endPage": "1"},
        "https://www.sse.com.cn/")
    records = response.json(parse_float=str)["result"]
    columns = ["SEC_CODE", "SEC_NAME", "STAT_DATE", "TOT_VOL"]
    return dict(columns=columns, data=[[r[k] for k in columns] for r in records])


def szse_table(start_date, end_date):
    """读取深圳市场公开下载表，以工作表原列名区分规模单位。"""
    import pandas as pd
    response = download(
        "https://www.szse.cn/api/report/ShowReport",
        {"SHOWTYPE": "xlsx", "CATALOGID": "scsj_fund_jjgm", "TABKEY": "tab1",
         "txtStart": date.fromisoformat(start_date).isoformat(),
         "txtEnd": date.fromisoformat(end_date).isoformat(), "jjlb": "ETF"},
        "https://www.szse.cn/market/fund/volume/etf/index.html")
    frame = pd.read_excel(BytesIO(response.content), dtype=str, engine="openpyxl")
    return dict(columns=list(frame.columns), data=frame.fillna("").values.tolist())


def manager_table(fund):
    """按表头定位管理人历史净值，既不使用累计净值也不按查询日期填空。"""
    from lxml import html
    url, params, headers = {
        "510050": ("https://fund.chinaamc.com/product/fundLishijingzhi.do",
                   {"fundcode": fund}, ["净值日期", "单位净值", "累计净值"]),
        "159919": ("https://www.jsfund.cn/Services/cn/jsp/product/NavHistory.jsp",
                   {"FundCode": fund, "SiteID": 1}, ["日期", "份额净值", "累计净值"]),
    }[fund]
    response = httpx.get(url, params=params, timeout=55)
    response.raise_for_status()
    for encoding in ("utf-8", "gb18030"):
        page = html.fromstring(response.content.decode(encoding, errors="replace"))
        for table in page.xpath("//table"):
            data = [["".join(cell.itertext()).strip() for cell in row.xpath("./th|./td")[:3]]
                    for row in table.xpath("./tr|./tbody/tr|./thead/tr")]
            if headers in data:
                return dict(columns=headers, data=[r for r in data[data.index(headers)+1:] if len(r) == 3])
    raise ValueError("未识别公开净值表")


DIRECT = {"sse": sse_table, "szse": szse_table, "hx": manager_table, "js": manager_table}

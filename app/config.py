"""运行配置：路径、持仓池、数据源开关。环境变量可覆盖。"""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("ETF_DATA_DIR", ROOT / "data"))
RAW_DIR = Path(os.environ.get("ETF_RAW_DIR", DATA_DIR / "raw"))

# 分钟线滚动保留的交易日数（技术方案首版建议 90，先实测再调整）
MINUTE_BARS_RETAIN_DAYS = int(os.environ.get("ETF_MINUTE_RETAIN", "90"))

# 请求间隔（秒）：对免费公开接口限频
REQUEST_INTERVAL_SEC = float(os.environ.get("ETF_REQUEST_INTERVAL", "0.5"))

# 日更时净值的增量回看天数；缺口补采独立于该值（catchup 用自己的 days）
NAV_INCREMENT_DAYS = int(os.environ.get("ETF_NAV_INCREMENT_DAYS", "7"))

# 盘中快照刷新间隔（秒）。前端轮询 30 秒，后台按源限频
QUOTE_REFRESH_SEC = int(os.environ.get("ETF_QUOTE_REFRESH", "30"))

# 持仓池口径：中央汇金两个主体在基金定期报告「前十大持有人」中的公开披露。
# 来源：2025 年基金年报，Wind 统计（中证金牛座 / 人民网 2026-04 报道）。
# 这是披露下限而非实际全部持仓；更新滞后于报告期。
HOLDERS = {
    "huijin_inv": "中央汇金投资有限责任公司",
    "huijin_am": "中央汇金资产管理有限责任公司",
}

# 持仓池 ETF：code -> (name, tracked_index, holders)
# holders 为披露该 ETF 的主体列表；同一 ETF 可被两个主体同时披露
POOL: dict[str, dict] = {
    "510300": {"name": "沪深300ETF华泰柏瑞", "index": "沪深300", "holders": ["huijin_inv", "huijin_am"]},
    "510310": {"name": "沪深300ETF易方达", "index": "沪深300", "holders": ["huijin_inv", "huijin_am"]},
    "510330": {"name": "沪深300ETF华夏", "index": "沪深300", "holders": ["huijin_inv", "huijin_am"]},
    "159919": {"name": "沪深300ETF嘉实", "index": "沪深300", "holders": ["huijin_inv", "huijin_am"]},
    "510050": {"name": "上证50ETF华夏", "index": "上证50", "holders": ["huijin_inv", "huijin_am"]},
    "510100": {"name": "上证50ETF易方达", "index": "上证50", "holders": ["huijin_inv"]},
    "510500": {"name": "中证500ETF南方", "index": "中证500", "holders": ["huijin_inv", "huijin_am"]},
    "512500": {"name": "中证500ETF华夏", "index": "中证500", "holders": ["huijin_inv"]},
    "159922": {"name": "中证500ETF嘉实", "index": "中证500", "holders": ["huijin_inv"]},
    "512100": {"name": "中证1000ETF南方", "index": "中证1000", "holders": ["huijin_inv", "huijin_am"]},
    "159845": {"name": "中证1000ETF华夏", "index": "中证1000", "holders": ["huijin_inv", "huijin_am"]},
    "560010": {"name": "中证1000ETF广发", "index": "中证1000", "holders": ["huijin_inv", "huijin_am"]},
    "159629": {"name": "中证1000ETF富国", "index": "中证1000", "holders": ["huijin_inv", "huijin_am"]},
    "159915": {"name": "创业板ETF易方达", "index": "创业板指", "holders": ["huijin_inv", "huijin_am"]},
    "159952": {"name": "创业板ETF广发", "index": "创业板指", "holders": ["huijin_inv"]},
    "159977": {"name": "创业板ETF天弘", "index": "创业板指", "holders": ["huijin_inv"]},
    "588080": {"name": "上证科创板50ETF易方达", "index": "科创50", "holders": ["huijin_inv", "huijin_am"]},
    "588050": {"name": "上证科创板50ETF工银瑞信", "index": "科创50", "holders": ["huijin_inv"]},
    "510180": {"name": "上证180ETF华安", "index": "上证180", "holders": ["huijin_inv"]},
    "510230": {"name": "上证180金融ETF国泰", "index": "上证180金融", "holders": ["huijin_inv"]},
    "159901": {"name": "深证100ETF易方达", "index": "深证100", "holders": ["huijin_inv", "huijin_am"]},
    "515800": {"name": "中证800ETF汇添富", "index": "中证800", "holders": ["huijin_am"]},
    "560050": {"name": "MSCI中国A50互联互通ETF汇添富", "index": "MSCI中国A50", "holders": ["huijin_am"]},
}

# 跟踪指数的展示顺序
INDEX_ORDER = [
    "沪深300", "上证50", "中证500", "中证1000", "创业板指", "科创50",
    "上证180", "上证180金融", "深证100", "中证800", "MSCI中国A50",
]

# 净申赎估算口径版本；规则变化时递增，历史重算保留旧版本
# 仅隔离环境显式开启 v2。未升级的运行库仍走旧写入和计算路径。
FLOW_METHOD_VERSION = os.environ.get("ETF_FLOW_METHOD", "v1")
if FLOW_METHOD_VERSION not in ("v1", "v2"):
    raise ValueError("ETF_FLOW_METHOD 只接受 v1 或 v2")


def ensure_dirs() -> None:
    """创建数据根目录和原始响应目录，保留已有文件。"""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    RAW_DIR.mkdir(parents=True, exist_ok=True)


def pool_codes() -> list[str]:
    """按持仓池配置顺序返回独立的基金代码列表。"""
    return list(POOL.keys())

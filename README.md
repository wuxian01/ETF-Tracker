<div align="center">

# ETF-Tracker

**中央汇金披露持仓 ETF 观察看板**

23 只 ETF · 11 类指数 · 沪深两市

[看板预览](#看板预览) · [快速开始](#快速开始) · [数据口径](#数据口径) · [阿里云部署](docs/deployment.md) · [Apache 2.0](LICENSE)

</div>

![持仓池综合成交看板，展示每日量额、分时成交和指数分布](docs/screenshots/pool.png)

从基金定期报告中选出中央汇金持有的 ETF，跟踪它们在二级市场的成交情况，以及基金总份额的每日变化。数据保存在自己的 SQLite 数据库中，已有历史记录可离线查询。

> [!IMPORTANT]
> **看板能观察基金整体的变化，无法识别交易账户。** 持有人标签来自历史披露。净申赎金额是全体投资者的估算值，不能据此推断中央汇金当日买卖了多少。

## 看板预览

| 想了解什么 | 从哪里看 | 重点指标 |
| --- | --- | --- |
| 哪类指数的 ETF 成交放大了？ | 持仓池综合成交 | 日成交额、前五日均值、分指数占比 |
| 单只基金的规模怎么变？ | ETF 份额与申赎 | 总份额、单位净值、近 5 日与 20 日净申赎 |
| 数据更新到哪一天？ | 数据状态 | 最新行情日、采集目标日、任务结果 |

<details>
<summary><strong>查看单只 ETF 的份额、净值和净申赎</strong></summary>

![单只 ETF 详情](docs/screenshots/etf.png)

</details>

<details>
<summary><strong>查看采集进度和失败记录</strong></summary>

![数据状态](docs/screenshots/status.png)

</details>

## 快速开始

在 macOS 或 Linux 上准备 Git 和 Python 3.13。首次采集需要联网，耗时取决于上游响应。

```bash
git clone https://github.com/wuxian01/ETF-Tracker.git
cd ETF-Tracker
python3.13 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m app init
.venv/bin/python -m app catchup 10
.venv/bin/python -m app serve
```

打开 [本地看板](http://127.0.0.1:8000/)，先在「数据状态」检查采集结果。首日没有上一交易日份额，净申赎留空。仓库不包含预填数据库。

### 日常使用

在项目目录执行以下命令。请等当前采集结束后再开始下一项。

| 用途 | 命令 |
| --- | --- |
| 盘后更新日线、份额、净值和净申赎 | `.venv/bin/python -m app update` |
| 回补最近 30 个交易日的份额及相关数据 | `.venv/bin/python -m app catchup 30` |
| 刷新交易日历 | `.venv/bin/python -m app calendar` |
| 单独获取分钟线或行情快照 | `.venv/bin/python -m app minute` 或 `.venv/bin/python -m app quotes` |
| 查看所有命令 | `.venv/bin/python -m app --help` |

**需要长期运行？** [阿里云 ECS 单机部署指南](docs/deployment.md) 包含持久化存储、后台服务、定时采集、访问控制和备份恢复。

## 数据口径

观察池依据 2025 年基金年报前十大持有人信息整理。汇金投资涉及 21 只，汇金资管涉及 15 只，两者有重叠。[当前配置](app/config.py) 去重后共 23 只。页面提供持有人标签，尚未提供逐期机构持仓数量。

**净申赎估算金额 =（当日总份额 − 上一可比交易日总份额）× 当日单位净值**

例如，份额从 10 亿份增至 10.2 亿份，单位净值为 4 元，估算净申购为 **0.8 亿元**。二级市场成交额另行统计。缺少基期、同日净值或中间交易日份额时，应留空。

| 数据 | 来源 | 单位 |
| --- | --- | --- |
| 日线行情 | 新浪财经，失败时尝试东方财富 | 价格为元，成交量为手，成交额为元 |
| 基金份额 | 上交所、深交所日频数据 | 份 |
| 单位净值 | 东方财富 | 元 / 份 |
| 分钟线与快照 | 东方财富，单独采集 | 页面成交额按亿元展示 |
| 交易日历 | 新浪财经，失败时按工作日近似 | 日期 |

### 解读历史数据时要注意

- 最新行情日只能说明行情进度。份额和净值可能稍后披露，请分别核对日期和有效天数。
- 历史接口回溯范围可能变化。当前补采的净值按自然日回看，长区间可再依次运行 `navs`、`flow` 补充净值并重算。
- 同日多来源份额可能重复显示。历史成交与申赎覆盖区间不同，对照图可能错位。遇到份额折算或异常波动时请核对基金公告。
- 分钟线受上游限流影响，历史分时切换尚不完整。

## 运行架构

Python 采集进程通过 AKShare 获取数据，校验后写入 SQLite（WAL）。FastAPI 查询同一数据库，并提供原生 HTML、JavaScript 和 ECharts 页面。浏览器查询历史数据无需直接请求行情源。

[采集适配器](app/adapters/) · [净申赎计算](app/flows.py) · [查询接口](app/api/) · [核心测试](tests/test_core.py)

运行 `.venv/bin/python -m pytest tests/ -q` 检查重复写入、交易日缺口、单位换算和窗口汇总。

<div align="center">

# ETF-Tracker

**国家队持仓 ETF 看板 · 个人数据工具**

[![Python](https://img.shields.io/badge/Python-3.13-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.11x-009485?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![SQLite](https://img.shields.io/badge/SQLite-WAL-003B57?logo=sqlite&logoColor=white)](https://www.sqlite.org/)
[![License](https://img.shields.io/badge/License-Apache%202.0-blue.svg)](LICENSE)
[![Tests](https://img.shields.io/badge/tests-7%20passed-brightgreen)](tests/test_core.py)

> 免费数据源采集 → SQLite 逐日留存 → FastAPI 查询 → 静态页面展示
> 模块化单体，不引入微服务与前端构建系统

[看板预览](#界面预览) · [快速开始](#快速开始) · [数据口径](#数据口径) · [架构](#架构) · [已知限制](#已知限制)

</div>

---

## 它能做什么

跟踪中央汇金两家主体在基金定期报告中披露的持仓 ETF，回答三个问题：

| 问题 | 看板页面 | 关键图表 |
|---|---|---|
| 国家队持仓 ETF 整体成交是否放大？ | 持仓池综合成交 | 日度量额双轴、分时累计、按指数拆分 |
| 单只 ETF 的份额如何变化？ | ETF 份额与申赎 | 份额＋净值双轴（留存期前留空） |
| 申赎是否真金白银在流入？ | ETF 份额与申赎 | 净申赎估算柱、申赎与成交对照、多窗口汇总 |
| 数据到底可不可信？ | 数据状态 | 每个采集任务的目标日、状态、覆盖与失败原因 |

<details>
<summary><b>当前数据快照</b>（2026-12-08 真实数据，非模拟）</summary>

| 指标 | 数值 |
|---|---|
| 持仓池 | 23 只 ETF，11 类跟踪指数 |
| 日线覆盖 | 22 个交易日 |
| 当日成交额合计 | 405.8 亿元 |
| 当日成交量合计 | 17,352 万手 |
| 510300 最新份额 | 594.54 亿份 |
| 510300 今日净申赎 | −8.91 亿元（净赎回） |
| 510300 近 20 日净申购 | +528.66 亿元 |

**手算校验**：510300 在 12-04 净申购 +89.9 亿、12-07 净申购 +70.7 亿，均与页面结果一致。

</details>

---

## 界面预览

### 持仓池综合成交

![持仓池综合成交](docs/screenshots/pool.png)

### ETF 份额与申赎

![ETF 份额与申赎](docs/screenshots/etf.png)

### 数据状态

![数据状态](docs/screenshots/status.png)

---

## 快速开始

```bash
# 1. 环境
python3 -m venv .venv
.venv/bin/pip install -i https://mirrors.aliyun.com/pypi/simple/ \
  akshare pandas fastapi "uvicorn[standard]" pytest httpx

# 2. 初始化：建表、写入 23 只持仓池、刷新交易日历
.venv/bin/python -m app init

# 3. 采集（按需执行，顺序即依赖顺序）
.venv/bin/python -m app daily                # 日线行情：新浪主源，东财降级
.venv/bin/python -m app backfill-shares 120  # 沪市份额历史回补（可回溯）
.venv/bin/python -m app shares               # 当日份额：沪市 + 深市
.venv/bin/python -m app navs                 # 单位净值
.venv/bin/python -m app flow                 # 净申赎重算（依赖份额＋净值）
.venv/bin/python -m app minute               # 分钟线：仅东财，限流时需重试

# 4. 启动看板
.venv/bin/python -m app serve --port 8000
```

打开 <http://127.0.0.1:8000/>。测试：`.venv/bin/python -m pytest tests/ -q`（7 项）。

> 完整 CLI：`.venv/bin/python -m app --help`

---

## 数据口径

### 数据源

按指标选源，不绑定一家。下表为 2026-12-08 实测结论：

| 指标 | 来源 | 入库单位 | 覆盖范围与注意点 |
|---|---|---|---|
| 日线行情 | `fund_etf_hist_sina`（新浪） | 量=手，额=元 | 3532 根历史，沪深均可用；东财 push2 常限流，作降级 |
| 分钟线 | `fund_etf_hist_min_em`（东财） | 量=手，额=元 | 唯一来源，仅近 5 个交易日、不复权 |
| 盘中快照 | `fund_etf_spot_em`（东财） | 同上 | 限流时降级为最后一根日线 |
| 份额・沪市 | `fund_etf_scale_sse(date)` | 份 | 可回溯至少 6 个月 |
| 份额・深市 | `fund_etf_scale_szse()` | 份 | **仅当日快照**，必须每日留存，无法回补 |
| 单位净值 | `fund_exchange_nav_hist_em` | 元/份 | 分页约 178 次/只，全量拉取较慢 |
| 交易日历 | `calendar_trade_date_hist_sina` | — | 接口已更名，覆盖至年末 |

> 新浪日线 `volume` 单位为**份**，采集时除以 100 归一为手。校验模块用 `成交额 / (成交量 × 100) ≈ 收盘价` 反向检查，曾据此拦下单位错误数据。

### 净申赎估算

```
flow(T) = (shares(T) − shares(T−1)) × nav(T)
```

- **T−1 必须是相邻可比交易日**：若两份额日之间存在交易日（缺日），留空，不补零。
- **首日无基期**：留空，不产生虚假流量。
- **深市**：份额历史未留存时，净申赎留空。
- 这是**估算值**，不等同真实资金流，更不能据此判断交易主体。

### 持仓池口径

中央汇金投资（21 只）＋ 中央汇金资管（15 只），合并去重 **23 只**、11 类跟踪指数。来源为 2025 年基金年报「前十大持有人」披露——这是**披露下限**，且滞后于报告期。

---

## 架构

```mermaid
flowchart LR
    A["免费数据源<br/>新浪 / 沪深交易所 / 东财"] --> B["适配器<br/>统一字段与单位"]
    B --> C["质量校验<br/>日期・列・单位・缺失・突变"]
    C --> D[("SQLite WAL<br/>12 张表")]
    D --> E["FastAPI<br/>/api/v1/*"]
    E --> F["静态页面<br/>DAO 预取 + ECharts"]

    G["原始响应落盘"] -.-> C
    H["ingest_run<br/>采集审计"] -.-> D
```

**为什么不用微服务**：个人看板单机单用户，模块边界已由目录划分；采集与查询是两个进程、同一代码库。出现持续写争用或多机需求时再迁 PostgreSQL，届时改动集中在 `store.py` 与 `writers.py`。

**数据访问层**：前端 `window.DAO` 在页面加载时预取全部 `/api/v1/*` 数据，之后同步返回——这样原型页面的调用方式不用改。替换为真实 API 只是把 `data.js` 的实现换掉，页面与图表代码不动。

---

## 项目结构

```
ETF-Tracker/
├── app/
│   ├── config.py            # 持仓池定义、指数顺序、单位常量
│   ├── store.py             # SQLite WAL 连接与 12 张表 schema
│   ├── writers.py           # 幂等 upsert、ingest_run 记录
│   ├── flows.py             # 净申赎估算与多窗口汇总
│   ├── calendar.py          # 交易日历（akshare，含降级）
│   ├── raw_store.py         # 原始响应落盘，可追溯
│   ├── adapters/            # market.py（行情）、shares.py（份额/净值）
│   ├── ingest/              # validate.py（质量关卡）、jobs.py（采集任务）
│   ├── api/                 # queries.py（查询组装）、main.py（路由）
│   └── __main__.py          # CLI 入口
├── static/                  # index.html + js/ + vendor/echarts.min.js
├── docs/screenshots/        # 界面预览截图
├── data/                    # SQLite 数据库与原始响应（gitignore）
└── tests/test_core.py       # 核心不变量测试
```

---

## 验证

- **单元测试**（7 项）：幂等 upsert、空值拒绝、缺日留空、单位一致、校验规则、多窗口汇总
- **端到端**：真实采集 → SQLite → FastAPI → 三个页面，无头浏览器截图确认渲染
- **手算校验**：净申赎公式与库内结果逐日一致
- **质量自检**：`成交额 / (成交量 × 100) ≈ 收盘价` 拦截单位错误；未来日期、价格一致性异常均被拒绝

---

## 已知限制

1. **分钟线常缺**：东财 push2 限流频繁，当前环境未采集到。前端显示友好提示，限流恢复后执行 `python -m app minute`。
2. **深市份额无法回补**：接口只返回当日快照，历史依赖每日留存。首版仅 1 天数据，深市 ETF 净申赎留空。
3. **净值全量慢**：单只约 178 次分页请求，23 只可能超时，建议分批或只更新近期。
4. **历史失败记录**：数据状态页保留 2 条失败痕迹（进程中断、上游偶发 KeyError），相关数据已由后续任务补齐，以最新成功记录为准。
5. **两套预览**：静态原型在 `etf-dashboard-prototype/`，本项目访问 `http://127.0.0.1:8000/`。

---

## 许可

[Apache License 2.0](LICENSE)

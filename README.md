# ETF-Tracker

国家队持仓 ETF 个人看板。按技术方案 P0（数据地基）+ P1（核心看板）实现：免费数据源采集 → SQLite 留存 → FastAPI 查询 → 静态页面展示。模块化单体，不引入微服务与前端构建系统。

## 快速开始

```bash
# 环境
python3 -m venv .venv
.venv/bin/pip install -i https://mirrors.aliyun.com/pypi/simple/ akshare pandas fastapi "uvicorn[standard]" pytest httpx

# 初始化（建表、写入持仓池、刷新交易日历）
.venv/bin/python -m app init

# 采集
.venv/bin/python -m app daily          # 日线行情（新浪主源，东财降级）
.venv/bin/python -m app backfill-shares 120  # 沪市份额历史回补（可回溯）
.venv/bin/python -m app navs           # 单位净值
.venv/bin/python -m app shares         # 当日份额（沪市可回溯 + 深市当日快照）
.venv/bin/python -m app flow           # 净申赎重算
.venv/bin/python -m app minute         # 分钟线（仅东财，限流时需重试）

# 启动看板
.venv/bin/python -m app serve --port 8000
# 打开 http://127.0.0.1:8000/
```

测试：`.venv/bin/python -m pytest tests/ -q`（7 项）

## 目录结构

```
app/
  config.py            持仓池定义（23 只）、指数顺序、单位常量
  store.py             SQLite WAL 连接与 12 张表 schema
  writers.py           幂等 upsert、ingest_run 记录
  flows.py             净申赎估算：相邻可比交易日份额差 × 当日净值
  calendar.py          交易日历（akshare，含周一至周五降级）
  raw_store.py         原始响应落盘（可追溯）
  adapters/            market.py（行情）、shares.py（份额/净值）
  ingest/              validate.py（质量关卡）、jobs.py（采集任务）
  api/                 queries.py（查询组装）、main.py（FastAPI 路由）
  __main__.py          CLI 入口
static/                index.html + js/（DAO 预取真实 API）+ vendor/echarts.min.js
data/                  SQLite 数据库与原始响应（gitignore）
tests/test_core.py     核心不变量测试
```

## 数据源与口径

实测结果（2026-12-08），按方案「按指标选源、不绑定一家」：

| 指标 | 主源 | 单位（入库） | 备注 |
|---|---|---|---|
| 日线行情 | 新浪 `fund_etf_hist_sina` | 量=手、额=元 | 3532 根历史，沪深均可用；东财 push2 常限流，作降级 |
| 分钟线 | 东财 `fund_etf_hist_min_em` | 量=手、额=元 | 唯一来源，仅近 5 个交易日、不复权 |
| 盘中快照 | 东财 `fund_etf_spot_em` | 同上 | 限流时降级为最后一根日线 |
| 份额（沪市） | `fund_etf_scale_sse(date)` | 份 | 可回溯至少 6 个月 |
| 份额（深市） | `fund_etf_scale_szse()` | 份 | 仅当日快照，无参数，必须每日留存 |
| 单位净值 | `fund_exchange_nav_hist_em` | 元/份 | 分页约 178 次/只，全量拉取较慢 |
| 交易日历 | `calendar_trade_date_hist_sina` | - | 已更名，覆盖至年末 |

**净申赎** = 相邻可比交易日份额差 × 当日单位净值。若两份额日之间存在交易日（缺日），留空不补零；首日无基期不留痕。这是估算值，不等同真实资金流，更不能据此判断交易主体。

**国家队持仓池**：中央汇金投资（21 只）+ 中央汇金资管（15 只），合并去重 23 只、11 类跟踪指数。来源为 2025 年基金年报「前十大持有人」披露，是**披露下限**且滞后于报告期。

## 页面

- **持仓池综合成交**：日度量额双轴、分时每分钟/累计成交额、按跟踪指数堆叠拆分、23 只清单（含持有人主体标识）
- **ETF 份额与申赎**：单只份额+净值双轴、净申赎柱（正红负绿）、申赎与成交对照、今日/昨日/近 5/近 20 日汇总
- **数据状态**：各采集任务的目标日期、状态、覆盖与失败原因

涨红跌绿（中国内地市场习惯）；空值显示 `--`，不在缺口间连线。

## 已知限制

1. **分钟线常缺**：东财 push2 限流频繁，当前环境未采集到。前端显示友好提示，限流恢复后执行 `python -m app minute`。
2. **深市份额无法回补**：接口只返回当日快照，历史依赖每日留存。首版只有 1 天数据，因此深市 ETF 净申赎留空。
3. **净值全量慢**：单只约 178 次分页请求，23 只可能超时。建议分批或仅更新近期。
4. **采集历史含失败记录**：数据状态页保留 2 条历史失败（进程中断、上游偶发 KeyError），相关数据已通过后续任务补齐，以最新成功记录为准。
5. 原型的预览服务与本项目服务是两套：静态原型在 `etf-dashboard-prototype/`，本项目访问 `http://127.0.0.1:8000/`。

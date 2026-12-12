# AGENTS.md

本文件是给 AI 编码助手看的项目说明。README.md 面向人，本文件面向 Agent，两者不要互相复制内容。

## 项目概述

- ETF-Tracker：中央汇金（国家队）持仓 ETF 看板，单人维护的个人数据工具。
- 技术栈：Python 3.13 + FastAPI + SQLite（WAL）+ 原生 HTML/JS + ECharts，模块化单体。
- 无微服务、无前端构建系统；采集与查询是两个进程、同一代码库。
- 持仓池：汇金投资 21 只 + 汇金资管 15 只，合并去重 23 只，11 类跟踪指数。

## 环境与命令

- 虚拟环境在 `.venv`，所有 Python 命令用 `.venv/bin/python`。
- 初始化：`.venv/bin/python -m app init`
- 采集：`daily` / `shares` / `backfill-shares N` / `navs` / `flow` / `minute`
- 日更：`python -m app update`（交易日门禁 + 文件锁防重入）；补缺口：`python -m app catchup N`（幂等）
- 服务：`python -m app serve`，默认只监听 `127.0.0.1:8000`，用 `ETF_HOST` / `PORT` 覆盖。
- 测试：`.venv/bin/python -m pytest tests/ -q`（7 项）。
- 完整命令清单：`.venv/bin/python -m app --help`。

## 强制约定

### 版本控制边界

- 只修改工作区文件，**禁止** `git add` / `git commit` / `git push` 或任何改变 Git 历史与远程分支的操作。
- 改动以未提交状态保留，由用户在 VSCode 中查看 diff 后自行决定提交。
- 仅当用户**本次明确要求**"提交/推送"时才可执行。

### README.md 准入

- README.md 只允许产品功能描述：定位、功能、界面预览、快速开始、部署、数据口径、架构、验证、已知限制。
- 禁止写入：本地环境配置（代理/VPN/shell 别名/个人端口）、临时排错记录、开发流程工具说明。
- README.md 中不得出现 OpenSpec 自身的介绍与用法。

### 数据口径（改动数据源或计算公式前必读）

- 日线主源新浪 `fund_etf_hist_sina`，东财 `fund_etf_hist_em` 降级；新浪 `volume` 单位是**份**，入库除以 100 转为手。
- 沪市份额 `fund_etf_scale_sse(date)`，可按日回溯。
- 深市份额 `fund_scale_daily_szse(start, end)`，深交所日频接口，可回溯约 6 个月，与快照接口口径一致。
  - 曾误用无日期参数的 `fund_etf_scale_szse()` 快照接口，错误得出"深市不可回溯"的结论，造成 2026-12-09～12-11 三天缺口。
  - **任何"某数据源不支持历史"的判断都必须先实测接口签名与返回，不要照搬注释或旧结论。**
- 单位净值 `fund_exchange_nav_hist_em` 支持日期区间；首建库可全量，日更只拉近 7 天。
- 净申赎公式：`flow(T) = (shares(T) - shares(T-1)) * nav(T)`
  - T-1 必须是**相邻可比交易日**；中间缺交易日则留空，不补零；首日无基期留空。
  - 单位：份额 = 份，净值 = 元/份，flow = 元。
- 校验不通过的行拒绝入库，不用旧值覆盖，不补零。
- 所有写入必须幂等（upsert）；单只标的采集失败不阻断其他标的。

### 展示约定

- 涨红跌绿（中国习惯，与欧美相反）。
- 页面金额按亿展示，成交量按万手展示。

## 验证

- 每次改动后运行 `.venv/bin/python -m pytest tests/ -q`。
- 质量自检：`成交额 / (成交量 × 100) ≈ 收盘价`，用于拦截单位错误；未来日期、价格一致性异常均须拒绝。

## 补充规范

- 更详细的准入与工作流规范见 `openspec/specs/`（`documentation/spec.md` 与 `workflow/spec.md`），`openspec/config.yaml` 含同等约束。
- 共享口径以本文件为准；修改本文件后，同步检查 `openspec/config.yaml` 的 context 是否需要对齐。

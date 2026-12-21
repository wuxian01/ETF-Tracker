# AGENTS.md

本文件是给 AI 编码助手看的项目说明。README.md 面向人，本文件面向 Agent，两者不要互相复制内容。

## 项目概述

- ETF-Tracker：中央汇金（国家队）持仓 ETF 看板，单人维护的个人数据工具。
- 当前运行栈：Python 3.13 + FastAPI + PostgreSQL 17+ 原生 HTML/JS + ECharts，模块化单体。
- 无微服务、无前端构建系统；采集与查询是两个进程、同一代码库。
- 持仓池：汇金投资 21 只 + 汇金资管 15 只，合并去重 23 只，11 类跟踪指数。

## 环境与命令

- 虚拟环境在 `.venv`，优先使用当前工作树的 `.venv/bin/python`。独立工作树可复用主工作树的解释器，保持数据目录隔离。
- 初始化：先配置 DATABASE_URL，执行 `.venv/bin/python -m alembic upgrade head`，再执行 `.venv/bin/python -m app init`
- 采集：`daily` / `shares` / `backfill-shares N` / `navs` / `flow` / `minute`
- 日更：`python -m app update`（交易日门禁 + 数据库会话锁防重入）；补缺口：`python -m app catchup N`（幂等）
- 服务：`python -m app serve`，默认只监听 `127.0.0.1:8000`，用 `ETF_HOST` / `PORT` 覆盖。
- 测试：仅在独立的 TEST_DATABASE_URL（库名以 _test 结尾）上执行 `.venv/bin/python -m pytest tests/ -q`。
- 完整命令清单：`.venv/bin/python -m app --help`。

## 强制约定

### Git 交付

- 完成任务并通过检查后，默认在当前开发分支直接暂存和提交本次改动，无需逐次确认。用户要求仅分析或暂不提交时遵从用户要求。
- 先检查工作树和暂存区，按文件或补丁选择改动。保留用户已有改动，不提交数据库、原始数据、日志、凭据或个人环境。
- 使用仓库当前 Git 身份（wuxian01）作为主作者和提交者，保留现有 Git 配置。提交标题采用 Conventional Commits 格式，用简短中文说明变更。
- Codex 参与的提交在正文后空一行，追加且仅追加一次 `Co-authored-by: Codex <codex@openai.com>`。保留其他共同作者署名。提交后核对主作者与共同作者。
- 交付时报告分支、提交短哈希、验证结果及未完成项。用户明确授权后再推送、合并、改写历史或部署到服务器。

### 架构与部署方向

- 按 [开发计划](docs/roadmap.md) 分版本实施，目标见 [架构决策](docs/architecture.md)。当前 [部署指南](docs/deployment.md) 适用于 PostgreSQL 版本。
- v0.2.0 使用 PostgreSQL + SQLAlchemy Core + Psycopg 3 + Alembic + Docker Compose。真实 PostgreSQL 隔离库验收，禁止自动回落 SQLite。v0.2.1 单独进行只读历史导入、对账和恢复演练。
- 逐步把 SQL 和来源去重移至 repositories，把日期对齐、覆盖率、统计口径归入 services。API 负责参数校验和返回结构。保留现有客户端兼容性。
- 计划用 Vue 3、TypeScript 和 ECharts 按页面替换原生前端。首页取汇总，详情按需加载。新页面验收后再移除对应旧页面。
- 采集独立于 Web 进程，目标环境以数据库作业锁防重入。DATABASE_URL 管理连接，ETF_DATA_DIR 保存原始文件，按 Asia/Shanghai 调度。结构变更要提供迁移、备份和恢复验证。
- 优先修复跨来源重复、交易日错位和覆盖不足。按代码、交易日选有效值，按计算版本和有效池成分汇总。分开标注机构披露、基金份额和估算金额。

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

# AGENTS.md

本文件是给 AI 编码助手看的项目说明。README.md 面向人，本文件面向 Agent，两者不要互相复制内容。

## 项目概述

- ETF-Tracker：中央汇金（国家队）持仓 ETF 看板，单人维护的个人数据工具。
- 当前运行栈：Python 3.13 + FastAPI + PostgreSQL 17+ 原生 HTML/JS + ECharts，模块化单体。
- 无微服务、无前端构建系统；采集与查询是两个进程、同一代码库。
- 持仓池：汇金投资 21 只 + 汇金资管 15 只，合并去重 23 只，11 类跟踪指数。

## 环境与命令

- 虚拟环境在 `.venv`，优先使用当前工作树的 `.venv/bin/python`。使用单一工作区，保留本地数据库、环境和未跟踪文件。
- 初始化：先配置 DATABASE_URL，执行 `.venv/bin/python -m alembic upgrade head`，再执行 `.venv/bin/python -m app init`
- 采集：`daily` / `shares` / `backfill-shares N` / `navs` / `flow` / `minute`
- 日更：`python -m app update`（交易日门禁 + 数据库会话锁防重入）；补缺口：`python -m app catchup N`（幂等）
- 服务：`python -m app serve`，默认只监听 `127.0.0.1:8000`，用 `ETF_HOST` / `PORT` 覆盖。
- 测试：仅在独立的 TEST_DATABASE_URL（库名以 _test 结尾）上执行 `.venv/bin/python -m pytest tests/ -q`。
- 完整命令清单：`.venv/bin/python -m app --help`。

## OpenSpec 版本工作流（自 v0.2.1 起强制）

所有版本，包括修复、重构、数据口径变更和部署变更，均使用本仓库的 spec-driven 工作流。以 `openspec/specs/` 记录已交付行为，以 `openspec/changes/<name>/` 记录拟议变更。路线图用于排期。历史补录不能当作跳过流程的先例。

1. **定位**　先执行 `openspec list --json` 和 `openspec list --specs`，确认当前工作树和相关规范。查看 `.agents/skills/openspec/SKILL.md`，按阶段读取对应技能。需求不清先 explore。复用已有变更，不重复建单。
2. **提案**　用 openspec-propose 创建带版本号和主题的变更。按 CLI 指令生成 proposal.md、design.md、specs/ 下的增量及 tasks.md。明确验收、排除项、依赖和回滚方案。执行 `openspec status --change <name> --json` 及 `openspec validate <name> --type change --strict`。
3. **审核**　向用户展示变更路径、方案和风险，等待对该具体方案的明确批准后再改业务代码。已有明确批准时记录范围即可。使用 openspec-update-change 处理范围变更。不得自行代签。
4. **实施**　使用 openspec-apply-change，读取 `openspec instructions apply --change <name> --json` 的上下文。按 tasks.md 顺序逐项实施并验证，只勾选已完成项。保留审批依据和变更记录。
5. **验证**　强制使用 openspec-verify-change。核对任务完整性、场景正确性和设计一致性，运行隔离 PostgreSQL 测试与专项验收。在该变更的 verification.md 中记录版本、审核依据、需求与测试映射、实际命令、结果、未覆盖项和回退说明。运行 `openspec validate --all --strict`。有阻塞项保持活动状态。
6. **归档**　用 openspec-archive-change 评估增量并同步正式规范，需要时调用 openspec-sync-specs。先核实任务全完成，避免同一增量重复同步。确认归档目录和正式规范内容，再执行 `openspec validate --all --strict`、`openspec validate --archived --strict` 和 `git diff --check`。禁止跳过校验。最后按 Git 约定提交，报告版本、验证结果、归档位置及提交号。

工具基线为 `@fission-ai/openspec@2.4.1`，使用当前 Node 用户环境安装。项目技能位于 `.agents/skills/`，更新时保留 Codex、CodeBuddy 和 verify 工作流。若 CLI 或技能缺失，先修复工具链，不退回无规范开发。历史核对见 [v0.1](openspec/changes/archive/2026-12-21-baseline-v0-1/verification.md) 和 [v0.2.0](openspec/changes/archive/2026-12-21-baseline-v0-2-0/verification.md)。

## 主线进度维护

每完成并验证一项主线任务，同步更新 [主线开发进度](docs/progress.md)。将对应项标为 `[x]`，在该项下方紧接一段「下一步」，写明下一项任务及预期成果。版本通过退出条件后再勾选版本、附验收依据，更新总览、阶段计数和下一项。已有的下一步说明随历史保留。主线结束时注明已全部完成。

## 强制约定

### 函数说明与关键代码注释

- 今后每个新增或修改的自有函数都必须有中文函数说明，包括方法、构造函数、内部函数、异步函数、回调、脚本和测试函数。修改已有函数时同步补齐或更新说明。无需为此批量改动未涉及的旧代码、第三方库或生成文件。
- Python 使用函数体首条语句的三引号 docstring，JavaScript / TypeScript 在声明前使用 JSDoc。匿名函数、lambda 等不便附加文档的写法，在表达式或对应参数前就近说明。
#### 函数说明的详细程度

- 首句写清函数在业务流程中的职责、处理对象和结果。禁止仅翻译函数名或写“处理数据”“返回结果”等笼统说明。只有行为单一、无隐含约定和副作用的简单函数可用一句完整说明。
- 涉及业务计算、外部接口、持久化或多步骤处理时，必须分段说明以下适用内容。无关项可以省略。
  - **输入与前提**　逐项解释参数含义、单位、日期归属、时区、可选值及默认行为。依赖排序、去重或相邻交易日的，写明前提由谁保证。
  - **处理规则**　说明核心算法、选择依据和容易误解的分支。多源数据写明优先级、冲突处理及何时禁止降级。
  - **输出与边界**　说明返回结构、字段单位、空值及零值的区别。列出关键异常的触发条件、传播或恢复方式。
  - **副作用**　说明网络请求、文件写入、数据库事务、状态修改及重复执行的影响。涉及失败重试时说明停止条件和部分成功的处理方式。
- 涉及单位换算、跨日差分、精度取舍等容易误用的规则，至少给出一个具体输入与预期结果，必要时增加反例。测试函数写清初始条件、触发动作、预期结果及防止的回归问题。

#### 函数体与关键代码段

- 多步骤函数在每个主要处理阶段前写中文注释，说明该阶段解决的问题、依赖的前提以及交给下一阶段的数据。函数头的总体说明不能替代这些局部注释。
- 对非显然的分支、提前返回、过滤条件、特殊常量、单位换算、时间窗口、重试退避、事务与断点顺序，在代码旁解释选择依据和违反约定的后果。SQL、模块配置和前端状态处理同样适用。
- 例如，缺日差分处应写“前一开市日份额缺失时保留空值。若跨过缺口相减，会把多日变化误记为当天净申赎。”只写“判断是否为空”不合格。
- 避免逐行翻译语法、重复类型声明或为凑行数添加注释。修改逻辑时同步修订函数说明、示例及邻近注释，删除失效描述。

#### 提交前检查

- 按差异逐个检查变更函数，确认读者能从说明判断如何调用、结果如何解释、异常怎样处理，并从关键段注释理解为什么这样做。只统计注释数量或检查函数说明是否存在不能通过验收。
- 版本验收时在 `verification.md` 记录检查文件、函数范围、关键逻辑注释的具体位置和核对结果。发现缺失、空泛或与实现不符时，先修正再提交。

### Git 交付

- 只维护一个普通 Git 工作区。后续所有开发任务固定复用本地 `codex/etf-tracker` 分支，包括提案、实施、验证、归档及文档维护。无需按版本或任务新建分支，也不创建额外 worktree。
- 开始任务前检查工作区、当前分支及其与 `master` 的同步状态，保留已有提交与未提交改动。未经用户授权不合并、不推送、不删除分支。完成向 `master` 的合并或发布后，切回 `codex/etf-tracker` 继续开发。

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

# v0.2.2 验证记录

**状态 · 实施中，未达到归档条件。** 变更 `v0-2-2-verify-free-data-sources`，spec-driven，OpenSpec 2.4.1。审核依据为用户对本变更的明确批准「方案审核通过，严格按照OpenSpec流程，开始实施v0.2.2版本的全部16项开发任务，完成免费数据源实测，并同步更新主线开发进度表」。范围限公开免费、无登录、低频抽样和本地证据，不含业务采集、切库或部署。

[任务](tasks.md) · [实测报告](../../../docs/v0.2.2.md) · [复验方法](../../../docs/source-check.md) · [主线进度](../../../docs/progress.md)

## 验证维度

| 维度 | 本轮结论 |
| --- | --- |
| 完整性 | 7 项新增需求均有实现映射，当前尚缺 3.4、3.5 的现场观测 |
| 正确性 | 14 个场景均已检查代码和用例。盘中时点、实际可见界限仍未现场验证 |
| 一致性 | 独立 CLI、离线默认、单源串行、按批次存证。未改表、Web、调度、生产来源顺序或净申赎算法 |

## 场景映射

行号相对 `app/source_check/`，用例均在 `tests/test_source_check.py`。每行按规范场景先后列出两个核验点。

| 需求 | 两个场景与实现依据 | 用例及真实核对 |
| --- | --- | --- |
| 隔离 | 默认预览与复验、受限停源。`__main__.py:12–56`、`capture.py:59–140` | test_isolation、test_blind_replay、test_limits、test_official_and_stops，R/18 |
| 核心与扩展 | 12 格证据、缺格或备选受限。`plan.py:48–108`、`report.py:82–111,137–211` | test_extensions_and_gate、test_realistic_span_and_comparison，核对 R/Z/O/S |
| 跨度和深度 | 长窗空与旧日可用、固定范围与无日期快照。`report.py:65–79`、`normalize.py:118–164` | test_depth_and_coverage、test_identity_and_dates，S/H/B |
| 缺口与时效 | 字段缺失及请求失败、可见上下界。`normalize.py:105–164,185–193`、`report.py:114–134` | test_observations、test_clocks、test_depth_and_coverage，C 负例。真实 D 轮待补 |
| 主备和单位 | 百倍换算、冲突及证据不足。`normalize.py:70–102,167–182`、`official.py:17–62` | test_units_and_precision、test_realistic_span_and_comparison，R 与 O 对照 |
| 扩展及披露 | 行情时间与分钟缺口、正文未核和该表未披露。`report.py:12–52,190–211` | test_full_minutes、test_extensions_and_gate、test_index_and_integrity，E/1–5 与报告正文人工定位 |
| 留存和复核 | 可复验报告、缺件或篡改拒绝。`capture.py:80–169`、`__main__.py:43–56` | test_evidence、test_index_and_integrity、test_blind_replay，禁网双重复验 |

## 实际操作

1. 使用 `openspec list --json`、`openspec list --specs`、`openspec status --change v0-2-2-verify-free-data-sources --json`、`openspec instructions apply --change v0-2-2-verify-free-data-sources --json` 检查工作区和上下文，读取 proposal、design、tasks 和增量规范，逐项核对清单。
2. `.venv/bin/python -m pytest tests/test_source_check.py -q` 通过 14 项。实测前移除 DATABASE_URL 和 TEST_DATABASE_URL，默认预览及复验用 socket、Psycopg 拦截器确认零连接。实测入口只加载公开源客户端，逐批写本机证据。原始目录已用 `git check-ignore` 核对。
3. 在项目根目录逐组执行下列命令，每批保留原始清单，停源后不绕过限制。

```sh
unset DATABASE_URL TEST_DATABASE_URL
.venv/bin/python -m app.source_check plan --group recent
.venv/bin/python -m app.source_check run --live --group recent --batch dec21_recent
.venv/bin/python -m app.source_check run --live --group recent --only sz --batch dec21_sz
for g in extra controls span depth boundary official
do
  .venv/bin/python -m app.source_check run --live --group "$g" --batch "dec21_$g" --hold 东财行情
  sleep 2
done
```

历史命令只作审计，不应在已有目录上重复执行。重放参数见操作说明。正式数据源优先级没有变化。

## 结果与限制

- 2026-12-21 23:12:15–23:30:47（Asia/Shanghai），8 个批次共 118 次调用。逐批复制原件和校验副本到本机受控证据目录，在拦截网络、DNS 及数据库连接后按[操作说明](../../../docs/source-check.md)同序重放两次。输出字节完全相同，SHA-256 为 `498f8a224119025402c442aa06fafbb288e0b0faf46498ad3d2dc2d3e97b51bc`。两次退出码均为 1，待测分组为 intraday、close。12 格都有真实样本，五日 60/60。67 个计划请求因同一行情提供方限制跳过，有 R/18 佐证，不能算作 67 次独立失败。备源候选只有 159919 的嘉实净值。
- 隔离 PostgreSQL `etf_test` 执行 `.venv/bin/python -m pytest tests/ -q --tb=short --maxfail=1`，51 通过，1 条 Starlette 测试客户端弃用警告。检查专用入口、限速重试、原表摘要、来源映射、样本日、时间窗及差异保留逻辑。31 个实现函数和 15 个测试及辅助函数均有中文说明，关键业务判断附注释。
- `openspec validate v0-2-2-verify-free-data-sources --type change --strict` 通过，`openspec validate --all --strict` 9/9，`openspec validate --archived --strict` 3/3，`git diff --check` 通过。提交范围仅工具、测试、忽略规则及文档。无原始数据、凭据或个人配置。
- **关键阻塞 2 项**。tasks.md 3.4 尚缺 12 月 22 日盘中两轮，按真实开始时间核对各品种至少相隔 5 分钟，复查分钟与快照字段和发布方点数。3.5 尚缺 D 日两轮及次日一轮，需逐来源更新首次可见上界或区间。错过时段则核对新交易日另测。不允许历史结果替代。
- **限制**。东财行情限流，深市无日期快照 TLS 失败，华夏自动解析为空，510300 中报以公开转载的原文核对。详见报告的受限记录及上下游关系。保留失败凭据，确认恢复后才补测。当前清单只覆盖已采批次，现场采样完成后需再次重放、更新摘要与报告，重新验证。未归档，未同步正式规范。

## 回退

停止实测命令并取消尚未执行的现场观测，保留已采证据与校验副本。若需撤回工具，单独回退对应提交并继续保护本机私有证据目录。未改生产应用、数据表或正式调度，无需恢复数据库。

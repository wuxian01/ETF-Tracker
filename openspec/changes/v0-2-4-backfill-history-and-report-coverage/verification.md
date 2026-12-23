# Verification · v0.2.4 阶段检查

2026-12-23，spec-driven。提案基线 15ee605，用户明确批准开始实施，优先现场无关任务，最后一轮采样后再复核。当前完成 11/16。核查依据为 proposal、design、两份增量规范、tasks 和[运行说明](../../../docs/v0.2.4.md)。

| 能力与需求 | 实现和验证 | 边界 |
| --- | --- | --- |
| 历史池与指数归属 | plan.applicable、calendar_axis、shards 和 report.analyse。test_plan、test_report、test_boundaries 覆盖区间退出、指数变更、资料冲突和未知市场日历 | 历史完整名单与资料出处仍需逐批核验 |
| 历史覆盖报告 | test_report、test_sources、test_boundaries 覆盖当前池回溯、历史与观察池、未知分母、首尾有效但中间缺失、真实零额及指数缺日 | 真实完整日数待历史采集 |
| 独立历史对账 | test_same_day_offset_and_split 与 test_report。基期折算前 100 份、比例 2、当日 210 份、净值 3 元，独立计算 30 元。同日两只各偏差正负一元，汇总金额相同且差异清单有两项 | 已验证固定夹具，真实批次待对账 |
| 历史区间补采与恢复 | test_plan、test_sources、test_resume、test_saved_response_and_cli。验证按日共用请求、截断补查、预算、限流、锁释放和保存断点。原件已持久化后中断可恢复，摘要校验通过且网络调用不增加 | 上游实际耗时、磁盘和可持续调用量待试点 |
| 历史深度与指数证据 | 指数收盘与 ETF 核心字段分别列示，按有效映射调度并导出关系。已有历史探针用于选择后续短窗。test_sources 重放缺日与降级 | 更早年份连续深度和扩池复核依赖 4.2 |

## 检查结果

- 已运行 openspec list、status、instructions apply 并核对变更上下文。完成项为 1.1–1.4、2.1–2.3、3.1–3.4。
- 执行 .venv/bin/python -m pytest tests/ -q --tb=short --maxfail=1，显式连接 etf_test 的随机模式。83 项通过，一条测试客户端第三方依赖弃用提示。全部源响应使用固定样本。
- test_backup_history 在随机模式以 PostgreSQL 二进制 COPY 保全三张新增表，执行结构回退、v1 金额检查、重新升级、恢复顺序与 identity 序列校准，冻结摘要及重放结果一致。旧迁移与已有 75 项测试参与全量回归。
- openspec validate 本变更 --type change --strict 通过。--all --strict 通过 11 项，--archived --strict 通过 3 项。另检查工作区与暂存差异。
- 注释核查覆盖 app/backfill 中全部函数、迁移的 upgrade/downgrade 及新增测试和内层回调。plan.py 的建单冻结及预算解释额外基期与单日补查，runner.py 的 execute 标明事务与崩溃恢复点，report.py 的 analyse 解释缺值、逐键差分及聚合，CLI 说明只读对账和离线重放。
- 回退途径为保全原件和冻结报告后停用历史 CLI；需撤销结构时使用经过独立恢复验证的备份，降级会删除新增批次表。

## 待完成

2.4 须等前序两版验收后试采四只基金一个月。4.1 依赖实际试采预算，4.2 需实测早期短窗并核查观察池资料，4.3 需交付真实批次。4.4 的隔离演练已完成，前述证据齐备后再执行最终验证与归档评估。维持活动变更。

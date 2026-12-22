# Verification · v0.2.3 数据口径校正

2026-12-22 · OpenSpec 2.4.1 · spec-driven · 活动变更，阶段验证

审核依据为提案提交 `0d23100` 及用户明确同意「方案审核通过，严格按照OpenSpec流程，开始实施v0.2.3版本的全部18项开发任务，优先完成不依赖v0.2.2现场采样的部分」。范围见 [proposal.md](proposal.md)、[design.md](design.md)、[任务清单](tasks.md) 和 [版本报告](../../../docs/v0.2.3.md)。

## Summary

| 维度 | 阶段核查 |
| --- | --- |
| 完整性 | 16/18 项完成，6 项新增需求、2 项修改需求均有实现位置。4.3 和 5.2 仍未完成 |
| 正确性 | 22 个场景有离线测试或独立 PostgreSQL 证据。未验证真实分钟单位、现场源时点和披露区间，原因为五轮采样尚未发生 |
| 一致性 | 核对现有 CLI 作业锁、事务、v1 默认值、v2 独立读写、API 单请求一致性和注释。未切换生产环境，未归档 |

## Requirement and scenario coverage

测试默认位于 `tests/test_quality.py`。下表中的金额在入库时按元核对，避免展示值四舍五入掩盖差异。

| 需求与场景 | 代码位置 | 验证证据 |
| --- | --- | --- |
| 运行库与结构初始化 · 4 个场景。空库连接、重复升级、拒绝配置、带数据升级 | `app/store.py`、`migrations/versions/0002_quality.py:8` | `tests/test_postgres.py` 的 test_no_sqlite_fallback 和 test_migrations，test_old、test_upgrade_preserves_keys、test_rehearsal。旧行不自动获可信状态，升级后 15 张业务表和版本表 |
| 可追溯的有效值选择 · 3 个场景。同值乱序、冲突或未知日期、混合来源 | `app/quality.py:31`、`app/quality.py:111` | test_sources、test_conflict、test_units_and_nav、test_replay_columns。保留实际接口和旧标签，重复写入不覆盖原件，显式修订必须匹配同键 |
| 字段和单位归一 · 3 个场景。份额尾差、错日净值、分钟百倍差 | `app/quality.py:78`、`app/quality.py:168`、`app/ingest/verified.py:201` | test_units_and_nav、test_replay_columns、test_minutes。核对 R/3、O/1、R/4、R/17、R/13、Z/1、O/6 的字段或最小等价样本。分钟使用合成数据，缺单位不入选 |
| 按交易日核对补采 · 2 个场景。跨长假、区间截断与限流 | `app/calendar.py:131`、`app/ingest/verified.py:116`、`app/ingest/verified.py:157` | test_calendar、test_catchup_long_break、test_clipped_and_stopped、test_cli、test_close_boundary。五日两只三类共 30 项，另有 2 个基期。长窗 86/125，限流后停止，39 个缺口重跑不增加 |
| 相邻日净申赎 · 5 个场景。正额、缺基期或净值、零额、休市与未知日历、折算 | `app/flow_v2.py:14`、`app/flow_v2.py:107` | test_series、test_split、test_pool_ledger。10 亿份增至 10.2 亿份、净值 4 元时为 8000 万元。确认拆分样本为 30 元，待核留空 |
| 独立版本重算 · 1 个场景。修订重跑 | `app/quality.py:127`、`app/flow_v2.py:80`、`app/flows.py:54` | test_recompute_and_rollback、test_rehearsal。补齐中间日恢复两笔，冲突时撤回两日，中断回滚后原 v1 与 v2 金额均不变 |
| 看板同日同版本对账 · 3 个场景。序列起点、双版本、末日无人覆盖 | `app/api/queries.py:191`、`app/api/queries.py:255`、`app/api/queries.py:282`、`static/js/app.js:268` | test_windows_and_api、test_pool_ledger、test_rehearsal 和 Node 日期关联检查。池与明细均排除同日 v1，末日为空且覆盖 0，昨日及 5/20 日窗口不前移 |
| 快照更新顺序 · 1 个场景。迟到或无时点 | `app/writers.py:151`、`app/api/queries.py:128` | test_concurrent_quotes。双连接并发首写、等时异值、跨日早盘与前日收盘、缺日期，抓取时间不替代源时间 |

## Checks

- `openspec list --json`、`openspec status --change v0-2-3-correct-data-semantics --json`、`openspec instructions apply --change v0-2-3-correct-data-semantics --json`。复核提案、设计、四份增量、任务和依赖。当前 16/18，前序版本 14/16。
- `.venv/bin/python -m pytest tests/ -q --tb=short --maxfail=1`。显式连接 `etf_test`，每例检查数据库名与随机模式，75 项通过。Starlette TestClient 提示 httpx 依赖弃用一次。测试未调用真实行情服务。
- `node --check static/js/app.js` 通过。另用 Node 对脚本中的 shareSummary 和按日映射逻辑执行 4 个断言，覆盖拆分、明确空变化、末日缺份额、错位日期及零额。未开展浏览器视觉回归。
- `openspec validate v0-2-3-correct-data-semantics --type change --strict` 通过。`openspec validate --all --strict` 通过 10 项，`openspec validate --archived --strict` 通过 3 项。Git 工作区和暂存区分别使用 `git diff --check`、`git diff --cached --check` 检查。

## Comment review

- `app/config.py` 的配置边界、`app/__main__.py:66` 的锁内分流、`app/ingest/jobs.py:113` 的批次计数和 `app/flows.py:54` 的版本隔离均有说明。
- `app/quality.py:41–145` 解释证据摘要、单位因子、冲突优先于排序、修订联动与缺口关闭。`app/ingest/verified.py:58–145` 解释请求间隔、限流停源、同日去重、单日补查和降级。`app/ingest/verified.py:211–239` 标明分钟网格、午休和缺口。
- `app/calendar.py` 的刷新、可信写入、连续性检查与 `app/flow_v2.py:37–118` 的待核比例、缺日中断和原子重算均说明适用条件。`app/writers.py:64`、`app/writers.py:151` 解释首次写锁与时点比较。
- `app/api/queries.py` 的行情投影、时效、快照、日线、分钟、汇总及明细按日期和版本注释。`static/js/app.js:202–276` 说明缺值、折算和不同日期起点的映射。迁移文件和 `tests/test_postgres.py`、`tests/test_quality.py` 的夹具、内层回调及测试说明覆盖输入、预期与失败边界。

## Reconciliation and rollback

测试模式中的二进制 COPY 导出 11 张旧业务表。两次升级、重算、保存新增证据、回退至 0001_pg、清空测试结构并重建恢复后，复核日历、份额、净值、行情、流量的基线投影及标的数。3 行旧份额含基期同日两来源，v2 取两个日期的份额与一条净值，形成 3 个有效键。基期新增空行，随后 v1 与 v2 均为 60 元、覆盖 1，未解释差异 0。另用两只标的验证汇总 4000 万元、覆盖 2。

此结果限于合成夹具。运行库未执行迁移。正式升级前要单独确认并验证 PostgreSQL 全库备份恢复。优先使用旧程序和 v1 保留新增证据，结构降级会删除新表及 v2 派生结果，不能直接用于未备份运行库。

## Issues and assessment

- **CRITICAL · 4.3**　`tasks.md:31`。等 v0.2.2 的 3.4、3.5 复验，核对原始时间、量纲、累计量、限流与可见区间。受限时逐项记录未证范围，保持未知单位隔离。
- **CRITICAL · 5.2**　`tasks.md:36`。前版尚未验收。待其验收及本版 4.3 完成后重跑全部检查，更新本记录与主线表，再判断能否交付。
- **WARNING**　测试客户端存在一条依赖弃用提示，后续更新测试依赖时重新验证兼容性。

两个阻塞项未关闭，现场复验及前版交付确认未完成。保留活动变更，不同步正式规范、不归档。

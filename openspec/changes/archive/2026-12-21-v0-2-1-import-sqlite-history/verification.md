# Verification Report: v0-2-1-import-sqlite-history

2026-12-21 · v0.2.1 · feature/v0.2.1 · PostgreSQL 17.12 / 0001_pg · SQLite 3.50.4

审批依据为提案提交 `5e9dfba` 之后用户明确批准全部 15 项开发任务、数据迁移演练、对账和恢复验证，并要求正式切换前再次确认。本次没有停写、切换运行库、推送远程或部署服务器。

## Summary

| 维度 | 结果 |
| --- | --- |
| 完整性 | 15 项任务，6 项新增需求，13 个场景。无删除或重命名 |
| 正确性 | 6/6 项有实现与验证，原有 14 项及新增 23 项测试全部通过 |
| 一致性 | 复用 app.store、既有 0001_pg、单库只读快照和独立候选库，未更改业务结构、算法与 API 数据契约 |

## 场景对应

下表测试均位于 `tests/test_history.py`。实现路径相对 `app/history/`。

| 场景 | 证据 |
| --- | --- |
| 备份包含空表 | snapshot.py 的 backup 与 inspect_backup，test_snapshot_wal 验证已提交 WAL、未提交行、空表和日期清单 |
| 快照不可信 | checked 与 test_invalid_backup，缺表、错误版本、变列、替换和损坏均在连接目标前失败 |
| 目标已有部分日历 | records.py 的 classify 与 test_plan，另在候选库确认日历并集 948 行 |
| 有冲突或非法行 | read_source、classify 与 test_plan、test_rejected，验证同键冲突、断开引用、非法值及重复键 |
| 执行条件失效 | runner.py 的 endpoint、identity、load_plan 和 importer.py 的 validate_progress，test_guard、test_wrong_revision、test_plan、test_baseline_drift |
| 同批多任务和多来源份额 | importer.py 的 execute 与 test_roundtrip，11 张非空样本表逐字段相同。真实 160 个任务对应 158 个批次号 |
| 无基期或缺交易日 | test_roundtrip、test_metrics 核对空值与 0、覆盖及有效天数，未重算净申赎 |
| 批次中断后重试 | test_crash 分别在批内、提交后写进度前中断，续跑与完整样本一致 |
| 并发或重复执行 | test_lock_and_sequence、test_empty_sequence、test_roundtrip 验证会话锁、序列领先、空表和重跑。真实重跑新增 0 行 |
| 两边行数相同但键或数值不同 | audit.py 的 reconcile、compare 与 test_diff_keys、test_metrics 验证等量换键、空值变化及同日抵消 |
| 金额差异被展示取整掩盖 | test_metrics 核对正负 0.02 元以及 0.01 元边界。初测发现合计零的不同小数位会误报，已规范十进制表示并复验 |
| 恢复验证与增量检查 | runner.py 的 check_live、dispatch 与 test_cutover_barriers 模拟失败及两类增量。真实恢复验证见下 |
| 切换后检查失败 | docs/history-migration.md 回退步骤、test_cutover_barriers 的隔离样本及两种 Compose 配置解析，核对额外键、旧基线未覆盖和连接可用。按范围未对运行服务实际切换 |

## 执行与结果

- 本机 `TEST_DATABASE_URL` 仅连接 etf_test，随机 schema。`.venv/bin/python -m pytest tests/ -q` 通过 37 项，现有 Starlette TestClient 使用 httpx 产生 1 条弃用警告。
- `docker compose build web` 构建本地 etf-tracker:0.2.1。`docker run --rm --network none etf-tracker:0.2.1 python -m app.history --help` 成功。分别用默认和叠加 compose.history.yaml 的 `docker compose --profile jobs config --format json` 解析连接，Web、采集、迁移三者均指向预期库。未输出凭据。
- 按 docs/history-migration.md 的环境及函数，执行 `history_tool backup`、`clone_db etf "$CAND" base`、`history_tool plan` 及以下命令。原运行库与还原基线的 pg_dump 数据摘要一致。试算拒绝 0 行、冲突 0 行，保留 23 条目标基础信息更新时间和 26 条目标独有日历。
- `openspec validate --all --strict` 通过 8 项，`openspec validate --archived --strict` 归档前通过 2 项，`git diff --check` 通过。

```bash
history_tool check-live --report "$REPORT"
history_tool execute --report "$REPORT"
history_tool verify --report "$REPORT"
history_tool resume --report "$REPORT"
history_tool verify --report "$REPORT"
clone_db "$CAND" "$REST" candidate
history_tool restore-check --report "$REPORT"
history_tool check-live --report "$REPORT"
```

| 实测 | 结果 |
| --- | --- |
| 原 SQLite | 11,853 行，4 个空表，行情截至 2026-12-11 |
| 原运行库 etf | 945 行，任务序列 (1, false)，前后基线及旧 SQLite 业务数据一致 |
| etf_v021_candidate | 26 批新增 10,934 行，重跑 0 行。合计 11,879 行，序列 (160, true) |
| 候选库与 etf_v021_restore | 均为基金 23、日历 948、日线 575、份额 2,015、净值 6,233、净申赎 1,925、任务 160。watchlist、benchmark_link、quote_latest、raw_file 均为 0 |
| 逐键和指标 | 多来源 90 组，值分歧 0。有效净申赎 1,902 行，未覆盖 23 行，全池覆盖 9 天。无未解释差异 |
| 只读查询 | 两库在只读事务调用 app.api.queries 的 list_pool、pool_table、pool_flow、daily_bars 和 flow（510300）、ingest_runs，结果逐项一致 |
| 恢复库序列探针 | 对账后按手册事务插入返回 161，大于最大 ID 160。回滚后探针记录 0 行。恢复库序列已消耗一次，候选库未消耗 |
| 运行服务 | docker compose ps 显示 Web 与 DB 健康，Web 容器内查询 current_database() 仍为 etf，日线 0 行 |

## 复验标识

备份和报告保存在本地受限目录 `data/migration/v021/`。SHA-256 如下。

| 对象 | 摘要 |
| --- | --- |
| history.sqlite | `2b51b3addd2176bceee6a8d2301388c8abe0ec5769be51245684276acef7d7df` |
| base.dump | `32408c71b02553067b2636293927c7776b0313436dc645144afcc6d92ede2b69` |
| candidate.dump | `ec3f84c8d7a5257b23ce68bda2b86841f9b1e084dd5ce7b7b0826ab178ce7420` |
| 候选与恢复库业务数据 | `6dfb63c6615891d540275c0d347ab7c823a8f094e6add12b85ed8d5fa9104eaf` |

## 限制与回退

无阻断项。现有测试客户端弃用警告不影响验收。历史迁移仅验证快照一致性，不代表历史覆盖完整、来源正确或已补齐近期行情。对账按当前规模将两库业务记录读入内存，写入按批次提交。本机同一 Docker 集群的恢复演练不涵盖异地灾备。

正式切换前必须取得授权、停写并复核增量，若有变化则重做演练。当前可直接继续使用原库。未来若切换失败，先停写并隔离备份新库，恢复原镜像与连接，核实健康后恢复原任务。增量逐键对账后再重试。

# 历史数据迁移与恢复演练 · v0.2.1

适用于本项目 v0.1 SQLite 和 v0.2.0 的 PostgreSQL 17（0001_pg）。在项目根目录使用 Bash、已安装依赖的 .venv 及受信的本地 .env。全程关闭 shell 跟踪。演练不停止服务。候选库和恢复库禁止其他进程写入。只使用自己生成的备份和报告。

## 1. 准备与快照

确认 Docker 数据盘能容纳两份新库及 WAL，主机能存放 SQLite 备份、两个逻辑备份和逐行报告。数据库角色应能读取源数据、建库和恢复。所有输出保存在本地受限目录，另做离机备份。命令要求新目录和新库名，任何一步失败即停，已有库不要覆盖。再次演练给两个库名追加同一数字后缀（如 _2），并使用新目录。

```bash
set -euo pipefail
umask 077
source .env
RUN=data/migration/v021
CAND=etf_v021_candidate
REST=etf_v021_restore
base="postgresql+psycopg://etf:$POSTGRES_PASSWORD@127.0.0.1:${ETF_PG_PORT:-55432}"
export DATABASE_URL="$base/etf" CANDIDATE_URL="$base/$CAND" RESTORE_URL="$base/$REST"
dbtool() { docker compose exec -T db "$@"; }
history_tool() { .venv/bin/python -m app.history "$@" --run "$RUN"; }
df -h .
dbtool df -h /var/lib/postgresql/data
dbtool pg_dump --version
dbtool psql -U etf -d etf -c "select datname from pg_database" -c "select rolcreatedb or rolsuper from pg_roles where rolname=current_user"
history_tool backup --source data/etf.db
clone_db() {
  local src=$1 dst=$2 tag=$3
  test ! -e "$RUN/$tag.dump"
  dbtool pg_dump -U etf -Fc -d "$src" > "$RUN/$tag.dump"
  shasum -a 256 "$RUN/$tag.dump" > "$RUN/$tag.sha256"
  shasum -a 256 -c "$RUN/$tag.sha256"
  dbtool createdb -U etf -T template0 "$dst"
  dbtool pg_restore -U etf --exit-on-error --single-transaction -d "$dst" < "$RUN/$tag.dump"
  dbtool psql -U etf -d "$dst" -c 'select current_database(), version_num from alembic_version'
}
clone_db etf "$CAND" base
```

核对 manifest.json 中的结构、SHA-256、行数及日期范围。只有已提交事务进入 history.sqlite。运行库与候选库的 11 张表及任务序列应一致，在试算时核对。若源版本、表集合、摘要或完整性错误，从可信原库重新备份。不要编辑清单绕过验证。

## 2. 试算

```bash
history_tool plan
REPORT="$RUN/plan.json"
```

省略动作时也是只读试算。DATABASE_URL 只允许 etf，候选和恢复地址必须显式提供并指向命名约定中的实际库。地址不附查询参数。plan.json 含导入前基线和敏感业务数据，不可提交。核对 counts 的 new、same、target_only、conflicts、rejected。仅 instrument.updated_at 的差异保留目标时间，见 retained_instrument_times。冲突或拒绝均非零退出，按表、键和字段排查，禁止跳过或原地修改历史值。

## 3. 执行与续跑

```bash
history_tool execute --report "$REPORT"
history_tool resume --report "$REPORT"
```

执行前再次校验候选库身份、原始基线、序列和试算结果。首次执行后第二条命令验证幂等性，预期 inserted 为 0。中断时检查 progress.json，使用相同目录和报告执行 resume，工具仅接受已提交前缀或领先一个完整批次的状态。出现计划外变更时保留诊断文件，重新建库试算。序列只向前校准，空库不会生成虚构任务。

## 4. 对账

```bash
history_tool verify --report "$REPORT"
```

verify.json 按表给出预期行数、实有行数与内容摘要。先按完整业务键逐字段核对，再比较 metrics 中各来源明细、多来源分歧、同日成交量额、各算法每日有效净申赎和覆盖数、逐基金最近 1/5/20 条及全部历史的有效天数与合计。仅比较历史已有记录，窗口不补日。全空合计为空，0 元计为有效值时必须有覆盖标志。

differences 包含缺失、额外、字段差和解释状态。单条和汇总金额使用元，绝对差超过 0.01 元标记 over_cent。任何差异均阻止验收，保留原报告逐条记录原因，解决来源问题后重新试算。多来源同日记录原样保留，单列分歧，不合并份额。

## 5. 恢复验证与切换条件

```bash
clone_db "$CAND" "$REST" candidate
history_tool restore-check --report "$REPORT"
history_tool check-live --report "$REPORT" --source data/etf.db
```

对比 verify.json 和 restore-check.json，确认摘要、总行数、序列、试算标识一致，两个 passed 均为 true。以下探针只在恢复库执行一次，事务回滚不会撤销 nextval 的消耗，故在完整对账后执行。重复恢复验证要另建空库。

```bash
dbtool psql -X -v ON_ERROR_STOP=1 -U etf -d "$REST" <<'SQL'
BEGIN;
SELECT current_database(), max(id) AS max_before FROM ingest_run;
INSERT INTO ingest_run(job,target_date,source,status,batch_id,started_at)
VALUES ('probe',current_date,'offline','pending','restore-probe',now()) RETURNING id;
ROLLBACK;
SELECT count(*) FROM ingest_run WHERE batch_id='restore-probe';
SQL
```

要求返回 ID 大于 max_before，回滚后探针行数为零。复验失败时禁止切换，保存报告和备份。check-live 对比重新取得的 SQLite 快照、原运行库全部业务键和序列，发现增量必须重新建立快照、重做演练。live.json 只描述原库变化，不代表切换已批准。

### 正式切换需单独授权

1. 保存旧镜像标识、原版 compose.yaml、配置和调度命令。提前用 `docker compose build web` 构建 v0.2.1，保留旧镜像以便回退。暂停所有写入口，包括系统定时器、在途采集及旧 SQLite 程序。停写后重新执行 check-live 和 verify 并检查候选备份校验值。确认仍与已验证的恢复结果匹配，任何变化均停止。
2. 仅做预览时执行下面的 config 校验，不会重建任何服务。正式切换时才允许使用同样两个 -f 参数重建 Web，迁移和调度命令也必须用相同覆盖文件及环境变量。db 服务仍使用原卷，不改 POSTGRES_DB。

```bash
export ETF_VERIFIED_DB="$CAND"
docker compose -f compose.yaml -f compose.history.yaml --profile jobs config --quiet
```

3. 经授权后用上述组合配置执行 up -d --no-build web，先核实实际连接、健康检查、历史区间、每日合计和序列，全部通过再恢复采集。默认 compose.yaml 仍指向原库。保留已验收快照和新库的独立备份计划。

### 回退

先停新写入并隔离新库，另建带时间戳的 pg_dump -Fc 备份。恢复原镜像及原调度配置，使用原 compose.yaml 单独启动 Web，核实旧库连接和健康状态后再恢复旧调度。不要删卷、覆盖旧库或自动回灌。将隔离备份恢复到另一新库，以切换前候选库备份为基线，按业务键列出新增、删除和修订记录。逐条对账并确认处置后再重试切换。

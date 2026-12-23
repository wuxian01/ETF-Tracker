# Proposal

## Why

现有查询集中在 queries.py，逐只汇总存在重复查询，历史日期缺少成分和披露可见日约束。主线 v0.3.0 需要稳定的查询和统计服务供新版看板使用。

## What Changes

- 增加按截止日、计算版本和有效池查询的服务，提供首页汇总、单只明细、覆盖状态及错误原因。
- 保留 /api/v1 契约，新增 /api/v2 查询入口。历史成分未知时明确返回未知分母。
- 使用同一只读快照和元级金额汇总，支持按日、月统计及分页明细。

## Capabilities

### New Capabilities

- query-statistics：历史查询与统计服务。

### Modified Capabilities

无。

## Impact

复用 PostgreSQL、v2 有效值及历史成分资料。依赖 v0.2.4 的已验证覆盖数据开展真实历史验收，先用固定夹具实施服务。页面改版、部署和批量补采归各自版本。

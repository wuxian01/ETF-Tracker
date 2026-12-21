# Proposal

## Why

v0.1 事后整理。以切换数据库前的 b89013f 为基线，区分已实现行为与后续规划。创建日期为补录日，没有追认当时已执行提案审批。

## What Changes

记录已有采集、净申赎、持久化、接口和看板契约。只补规范，不运行旧采集任务。

## Capabilities

### New Capabilities

- `data-collection`：行情、份额、净值与任务状态。
- `etf-flow`：净申赎与覆盖口径。
- `storage`：早期 SQLite 持久化。
- `dashboard-api`：只读接口与看板。

### Modified Capabilities

无。

## Impact

以 app、static 和 tests/test_core.py 为依据。未覆盖的历史日期和未披露的机构交易不能作为验收事实。

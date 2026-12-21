# Proposal

## Why

v0.2.0 事后整理。按 d8e492b 记录 PostgreSQL 实现与实际测试范围。补录不代表当时已经过 OpenSpec 提案审批。

## What Changes

- **BREAKING** 运行库从 SQLite 切换到 PostgreSQL，旧库不自动导入。
- 固化独立迁移、作业锁、隔离测试与容器编排的验收标准。

## Capabilities

### New Capabilities

- `deployment`：Compose 启动、健康检查与恢复。

### Modified Capabilities

- `storage`：替换运行库、事务与版本管理，保留业务键。
- `data-collection`：采集互斥扩展到所有写命令。
- `dashboard-api`：数值兼容和只读快照。

## Impact

影响 CLI、FastAPI、数据库连接、脚本和部署。沿用 v0.1 净申赎公式，历史导入和源数据纠错分别留给 v0.2.1 和 v0.2.3。

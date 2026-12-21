# Design

## Context
事后整理 d8e492b。沿用原有命令和接口，只切换开发运行库。

## Goals / Non-Goals
统一运行环境，验证结构、持久化和事务。排除旧库导入、生产权限配置与阿里云上线。

## Decisions
SQLAlchemy 管理 Psycopg 连接池，Alembic 独立升级。日期使用 DATE，行情 ts 为上海本地时间，采集时间使用 TIMESTAMPTZ。库内使用 NUMERIC，API 输出 JSON 数字。作业锁跨短事务保持，接口使用只读一致性快照。

## Risks / Trade-offs
初始迁移退回 base 将删除表，仅在隔离环境演练。保留旧程序和原库，恢复时用独立目标库核验，参见 docs/deployment.md。两个版本的数据不会自动同步。

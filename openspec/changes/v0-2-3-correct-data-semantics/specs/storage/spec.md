# Spec Delta

## MODIFIED Requirements

### Requirement: 运行库与结构初始化
运行库 SHALL 通过 DATABASE_URL 连接 PostgreSQL 17，以 Alembic 独立管理业务表结构。连接和 API 请求不得自动建表或回落 SQLite。

#### Scenario: 新库首次连接
- **WHEN** 已连接到尚未执行迁移的 PostgreSQL 空库
- **THEN** 普通连接不创建业务表，必须单独执行结构迁移后才能启动看板与初始化基础信息

#### Scenario: 空库升级
- **WHEN** 执行两次 alembic upgrade head
- **THEN** 版本为 0002_quality，保留 15 张业务表和一张版本表，第二次升级不重复建表

#### Scenario: 不支持的配置
- **WHEN** 未提供连接地址或地址指向 SQLite
- **THEN** 连接初始化失败并提示配置 DATABASE_URL，旧文件保持原样

#### Scenario: 从已有运行库升级
- **WHEN** 对含有 v1 结果和历史来源的 0001_pg 数据库执行升级
- **THEN** 原有业务键、行数和金额不变，新增证据、选择、质量与事件表，日历来源未证实的旧记录标为未知

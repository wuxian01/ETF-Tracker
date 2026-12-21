## MODIFIED Requirements

### Requirement: 运行库与结构初始化
运行库 SHALL 通过 DATABASE_URL 连接 PostgreSQL 17，以 Alembic 独立管理业务表结构。连接和 API 请求不得自动建表或回落 SQLite。

#### Scenario: 新库首次连接
- **WHEN** 已连接到尚未执行迁移的 PostgreSQL 空库
- **THEN** 普通连接不创建业务表，必须单独执行结构迁移后才能启动看板与初始化基础信息

#### Scenario: 空库升级
- **WHEN** 执行两次 alembic upgrade head
- **THEN** 版本为 0001_pg，保留 11 张业务表和一张版本表，第二次升级不重复建表

#### Scenario: 不支持的配置
- **WHEN** 未提供连接地址或地址指向 SQLite
- **THEN** 连接初始化失败并提示配置 DATABASE_URL，旧文件保持原样

## ADDED Requirements

### Requirement: PostgreSQL 类型和隔离测试
系统 SHALL 使用 NUMERIC 存储金额及份额，交易日使用 DATE。数据库测试只连接独立的测试库。

#### Scenario: 测试隔离
- **WHEN** 启动数据库测试
- **THEN** 校验 TEST_DATABASE_URL 及实际库名以 _test 结尾，每项使用独立随机 schema，结束时仅清理自己的 schema

#### Scenario: 同键并发写入
- **WHEN** 两个连接同时写入同代码、日期、来源的份额
- **THEN** 最终只存在一条有效业务键记录

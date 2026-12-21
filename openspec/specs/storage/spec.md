# storage Specification

## Purpose

负责保存 ETF 基础信息、交易日历、行情、份额、净值、计算结果及任务日志，使采集和查询共享一致的业务键并支持重复写入。

## Requirements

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

### Requirement: 业务键与幂等写入
系统 SHALL 以代码、频率、行情时点、复权口径标识行情，以代码、交易日、来源标识份额与净值，以代码、交易日、算法版本标识净申赎。

#### Scenario: 同一行情修订
- **WHEN** 相同业务键的收盘价从 4.05 修订为 4.06
- **THEN** 仅保留该键一条记录，收盘价为 4.06

#### Scenario: 采集批次失败
- **WHEN** 批次在显式写事务内抛出异常
- **THEN** 该事务的写入全部回滚

### Requirement: PostgreSQL 类型和隔离测试
系统 SHALL 使用 NUMERIC 存储金额及份额，交易日使用 DATE。数据库测试只连接独立的测试库。

#### Scenario: 测试隔离
- **WHEN** 启动数据库测试
- **THEN** 校验 TEST_DATABASE_URL 及实际库名以 _test 结尾，每项使用独立随机 schema，结束时仅清理自己的 schema

#### Scenario: 同键并发写入
- **WHEN** 两个连接同时写入同代码、日期、来源的份额
- **THEN** 最终只存在一条有效业务键记录

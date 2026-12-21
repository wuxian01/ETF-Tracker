## MODIFIED Requirements

### Requirement: 作业互斥
所有写入型 CLI 命令 SHALL 在同一 PostgreSQL 数据库上使用会话级 advisory lock，覆盖整个作业并在归还连接池前释放。

#### Scenario: 重复触发
- **WHEN** 采集任务运行时另一连接请求同一作业锁
- **THEN** 后者跳过写入，前者释放后可再次获得锁

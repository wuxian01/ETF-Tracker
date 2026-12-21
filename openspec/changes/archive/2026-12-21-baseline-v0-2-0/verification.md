# 回溯核对 · d8e492b

依据 docs/v0.2.0.md、tests/test_postgres.py、migrations/versions/0001_pg.py、app/store.py、app/api/main.py 和 compose.yaml。历史验收覆盖真实 PostgreSQL、迁移往返、并发、API 数值类型和恢复。补录任务仅代表核对工作。

本次增量依赖 v0.1 先归档，替换 storage 运行库及 data-collection 互斥规则，保留业务键、窗口与原路由。严格校验通过。历史导入、真实行情全量验证及云端部署不属于该版本。

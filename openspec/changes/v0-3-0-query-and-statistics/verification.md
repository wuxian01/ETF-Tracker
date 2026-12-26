# v0.3.0 隔离实施记录

用户已批准修订方案，授权实施 1.1 至 4.3。此次结果覆盖 14/16 项。5.1 等待 v0.2.4 的真实批次验收，5.2 随后进行版本最终验证与回退演练，变更保持活动状态。

| 验收对象 | 证据与结果 |
| --- | --- |
| 1.1–1.2 兼容性和参数 | contracts.md、design.md 定义旧接口及四条新接口。tests/test_postgres.py 和 tests/test_quality.py 中的旧接口用例通过。 |
| 1.3、2.1 冻结与重放 | tests/test_query_statistics.py 的 fixture、publish、test_freeze_entry 在隔离库覆盖两代载荷、真实建单与冻结入口。重复冻结摘要一致，净额 30 元、成交额 30000 元。 |
| 2.2–2.4 可见性和贡献 | test_calendar_scope、test_visible_index_and_registration、test_future_and_bounds 覆盖未来公告、未知登记、指数生效、空观察池、未知分母及休市。 |
| 3.1–3.4、4.1 四接口及逐键对账 | test_queries 通过 HTTP 核对首两行 30 与 −30 元、尾两行真实零与缺基期，净额覆盖 3/4，成交额覆盖 4/4。逐日统计与同批单日结果一致。 |
| 4.2 跨事务重放 | 两次 HTTP 请求之间提交另一批快照，再用旧编号获取尾页；条件、日期或摘要改变时拒绝旧游标。 |
| 4.3 查询成本与异常 | test_query_cost 通过 SQLAlchemy 事件记录实际语句；test_future_and_bounds 核对错误码。 |

本机 PostgreSQL 隔离库、随机 schema，执行 `.venv/bin/python -m pytest tests/ -qs --tb=short --maxfail=1`，89 项通过，1 条 Starlette 测试客户端弃用提示。

| 固定摘要单日明细 | SQL 次数（含只读事务设置及截止日查询） | 返回行 | 载荷 JSON 文本字节 | 本次 HTTP 耗时 |
| --- | ---: | ---: | ---: | ---: |
| 4 只 | 3 | 4 | 3922 | 3.91 ms |
| 23 只 | 3 | 23 | 17918 | 4.67 ms |

两次 EXPLAIN 均按 history_snapshot_pkey 进行 Index Scan。字节数按 octet_length(payload::text) 计算。单请求读取整个所选批次；真实长区间的批次体积和实际响应耗时留待真实数据验收。

注释核对覆盖 app/api/snapshot.py 的快照选择、可见性、基期和覆盖计算，app/api/statistics.py 的参数、游标和事务边界，以及 app/backfill 下建单与冻结修改和新增测试函数。旧质量记录无可见日期，历史接口使用可核实的输入缺口解释原因。阶段性回退可撤销新增路由注册，旧查询仍走原入口；既有快照按原摘要保留。

# 回溯核对 · b89013f

本次只重读历史代码与测试，未向旧库写入，未重演当年的开发审批或在线采集。

| 能力 | 依据 |
| --- | --- |
| storage | app/store.py 的 11 个建表语句及 app/writers.py 的冲突键 |
| data-collection | app/adapters、app/ingest、app/__main__.py 的来源选择、校验和文件锁 |
| etf-flow | app/flows.py 与 tests/test_core.py 的缺日、窗口和单位用例 |
| dashboard-api | app/api/main.py 的 11 条业务路由、queries.py 及 static/js 的展示 |

补录变更通过严格校验。原版本 7 个核心测试无法覆盖全部场景。多来源重复、日历缺口、折算与图表对齐问题未在本次修复。

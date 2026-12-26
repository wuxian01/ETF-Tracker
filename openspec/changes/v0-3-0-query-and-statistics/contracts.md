# 查询契约样例

v1 基线以 app/api/main.py 的 /api/v1 路由及 tests/test_postgres.py、tests/test_quality.py 的有数与空库响应为准。meta.asOf 可为空，pool.items 为数组，pool/volume 与 pool/flow 用 dates 对齐，金额亿元、成交量万手；pool/minute 返回 date 和 bars。单只 bars、minute、share-nav、flow 以代码识别，quotes 和 runs 返回 items。保留 n、day_offset、limit 的原默认值及上下限。

v2 四条 GET 路径与参数见 design.md 的接口表。summary 和 statistics.items 共用 netFlow、turnover 两项，各返回 amount（十进制元字符串或 null）、expectedCount、effectiveCount、coverageRate（0–1 或 null）、status。示例：应测两只且唯一有效净额为零时，amount="0"，expectedCount=2，effectiveCount=1，coverageRate=0.5，status="partial"。instruments 返回 items、nextCursor，单只返回 item；错误示例为 HTTP 422，detail.code="invalid_parameter"，detail.parameter="cursor"。

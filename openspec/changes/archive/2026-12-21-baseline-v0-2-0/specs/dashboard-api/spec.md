## ADDED Requirements

### Requirement: PostgreSQL 响应兼容
数据库查询接口 SHALL 在请求内使用可重复读的只读事务，并维持 v0.1 的 JSON 数值与日期表示。

#### Scenario: 数值类型
- **WHEN** 请求行情、净值或净申赎
- **THEN** 非空数值为 JSON 数字，缺失为 null，日线日期为 YYYY-MM-DD

# dashboard-api Specification

## Purpose

面向持仓池、单只 ETF 和数据状态页面提供只读查询，统一浏览器显示的金额、数量及日期单位，支持在上游行情服务不可用时查询已保存的历史数据。

## Requirements

### Requirement: 看板查询契约
系统 SHALL 通过 /api/v1 提供 meta、pool、pool/volume、pool/minute、pool/flow、quotes、runs 及 instruments/{code} 下的 bars、minute、share-nav、flow。

#### Scenario: 查询单只 ETF
- **WHEN** 请求已有标的份额、净值和净申赎
- **THEN** 返回升序日期和相应序列，份额用亿份、净值用元每份、净申赎用亿元

#### Scenario: 查询未知标的
- **WHEN** 请求不在基础表中的标的日线、份额净值或净申赎
- **THEN** 返回 HTTP 404

#### Scenario: 看板展示
- **WHEN** 用户打开持仓池或单只 ETF 详情
- **THEN** 页面按涨红跌绿显示，成交量用万手，成交额用亿元，机构标签仅表示历史披露关系

### Requirement: 数据新鲜度
系统 SHALL 用最近日线日期和预期收盘日提供行情滞后状态，另行列出采集任务结果。

#### Scenario: 空库
- **WHEN** 尚无任何日线
- **THEN** meta.asOf 为空，行情新鲜度为 unknown，池成交序列为空

### Requirement: PostgreSQL 响应兼容
数据库查询接口 SHALL 在请求内使用可重复读的只读事务，并维持 v0.1 的 JSON 数值与日期表示。

#### Scenario: 数值类型
- **WHEN** 请求行情、净值或净申赎
- **THEN** 非空数值为 JSON 数字，缺失为 null，日线日期为 YYYY-MM-DD

# Spec Delta

## Purpose

为首页和历史分析提供可复算的基金池汇总、单只明细及覆盖状态查询。

## ADDED Requirements

### Requirement: 历史日期与成分

查询 SHALL 固定截止日、计算版本及当日有效池，资料可见日不得晚于查询截止日。

#### Scenario: 成分变动
- **WHEN** 基金在指定日退出历史池
- **THEN** 当日汇总排除该基金，前日按有效关系计入

#### Scenario: 资料未知
- **WHEN** 历史名单或日历未核实
- **THEN** 返回待核状态及空覆盖率

### Requirement: 汇总与明细

服务 SHALL 按元计算同一范围内的金额、有效数和应测数。

#### Scenario: 零额与缺失
- **WHEN** 两只基金分别为零额和缺净值
- **THEN** 覆盖为 1/2，汇总为零并列出缺口

#### Scenario: 分页明细
- **WHEN** 同日结果分页读取
- **THEN** 按稳定代码排序，全部页合计与汇总一致

### Requirement: 统计窗口

服务 SHALL 按已确认交易日输出日月统计，保留缺失覆盖。

#### Scenario: 月内缺日
- **WHEN** 月内部分开市日缺数据
- **THEN** 汇总有效金额并标记部分覆盖

### Requirement: 查询契约

服务 SHALL 保留 v1 并提供 v2 只读查询，同一请求使用一致性快照。

#### Scenario: 非法请求
- **WHEN** 日期范围倒置或版本非法
- **THEN** 返回明确的客户端错误

#### Scenario: 空库
- **WHEN** 范围内没有数据
- **THEN** 返回空序列和未知覆盖状态

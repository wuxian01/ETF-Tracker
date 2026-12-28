# v0.4.1 迁移与接口契约

用户本轮已批准前 14 项实施，最后两项保持等待。

| 旧页面 | 新页面对照与空缺约定 |
| --- | --- |
| 最新份额及变化 | 所选业务日份额（份转亿份），折算后变化；基期缺失为空 |
| 今日/昨日/5/20 日流量 | 选日及已加载开市日窗口；明确有效和应测天数，未知日历导致比例为空 |
| 份额/净值图及成交对照 | 逐业务日关联，全部缺失与零分别展示，日历未知保留断点 |
| 指数/报价及机构标签 | 当日可见指数；未保存的历史报价标为不可用；披露关系说明保留 |
| 全池日线新鲜度 | 当前逐代码、日线/份额/净值/成交额键，各市场分别判断 |
| 任务状态计数 | 当前同次读取的最近 limit 条窗口计数，含未结束任务 |

三条 GET 路径、默认值及上限沿用 design.md。series 的 items 保留 date、status、item、denominatorKnown，item 与同批单日详情原值一致；totals 两项沿用 Metric，计数单位为日。metadata 明示单位和批次。snapshots 返回 items、nextCursor，条目包含 snapshotId、generatedAt、start、end、method、sampleScope、codes。data-status 返回 checkedAt、cutoffDate、markets、items、counts、runs、runCounts、limit。

新鲜度四个字段为 日线、份额、净值、成交额。lagDays 以各市场连续已核日历的交易日计数；最新日与应有日相同为 fresh，1–2 为 lagging，≥3 为 stale。缺值或任一必要自然日的日历未知则 unknown、lagDays=null。时间输出均含 Asia/Shanghai 对应的 +08:00 偏移。

非法/重复/未知参数返回 422，未知摘要或区间内始终不可见的代码返回 404。空批次与不适用分别由 no_data、outside_scope、closed 表示。前端 URL 固定 snapshotId、date、start、end、scope、method，切换代码写入路径。

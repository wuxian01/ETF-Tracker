import Decimal from 'decimal.js'
import type { Metric, Row, Summary } from './model'

export interface SnapshotInfo { snapshotId:string; generatedAt:string; start:string; end:string; method:string; sampleScope:string; codes:string[] }
export interface Catalogue { items:SnapshotInfo[]; nextCursor:string|null }
export interface Contribution extends Row { shares:string|null; previousDate:string|null; previousShares:string|null; nav:string|null; ratio:string|null; reasons:string[]; evidence:Record<string,unknown> }
export interface Day { date:string; status:string; item:Contribution|null; denominatorKnown:boolean }
export interface Series extends Summary { code:string; start:string; end:string; items:Day[]; totals:Record<'netFlow'|'turnover',Metric>|null }
export interface FieldStatus { code:string; market:string; field:string; latestDate:string|null; expectedDate:string|null; lagDays:number|null; status:string }
export interface Run { id:number; job:string; source:string; status:string; rows:number|null; note:string|null; target_date:string; started_at:string; finished_at:string|null }
export interface DataStatus { checkedAt:string; cutoffDate:string; markets:Record<string,string|null>; items:FieldStatus[]; counts:Record<string,number>; runs:Run[]; runCounts:Record<string,number>; limit:number }

/** 在已加载日期轴上统计选日前窗口，未知日不删除，防止把五笔有效值误称五日。
 * 金额按元累加，全部缺失为空。knownDays 只计已确认开市日，完整窗口还要求无未知日历。
 */
export function windowMetric(items:Day[],date:string,size:number) {
  const days=items.filter(d=>d.date<=date && d.status!=='closed').slice(-size)
  const eligible=days.filter(d=>d.item?.netApplicable)
  const values=eligible.filter(d=>d.item?.netFlow!=null)
  const known=days.every(d=>d.denominatorKnown)
  const total=values.reduce((n,d)=>n.plus(d.item!.netFlow!),new Decimal(0))
  return { amount:values.length?total.toString():null, effectiveCount:values.length,
    expectedCount:known?eligible.length:null, knownDays:days.filter(d=>d.status==='open').length,
    full:known && days.length===size }
}

/** 份额存量从份转亿份，空值不补零。单位净值不使用此转换。 */
export function shares(value:string|null|undefined) {
  return value==null?'—':new Decimal(value).div(100000000).toFixed(8)
}

/** 显示带偏移的服务端时间为上海时区，避免浏览器所在时区改变批次含义。 */
export function shanghai(value:string|null|undefined) {
  return value?new Date(value).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'}):'—'
}

/** 将接口状态转换为页面提示，未知状态保留原文便于解释未来新增任务状态。 */
export function label(value:string) {
  return ({open:'开市',closed:'休市',unknown:'待核',outside_scope:'范围外',no_data:'暂无适用批次',
    fresh:'最新',lagging:'滞后',stale:'严重滞后',complete:'完整',partial:'已知合计',
    missing:'缺失',not_applicable:'不适用',ok:'成功',failed:'失败',running:'运行中',pending:'待处理'} as Record<string,string>)[value]??value
}

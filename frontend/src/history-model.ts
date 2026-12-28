export const views = {ranking:'申赎排行', instrument:'单只历史', heatmap:'申赎热力图', period:'周期统计'}
export type View = keyof typeof views
export type Cell = string | number | boolean | null | unknown[] | Record<string, unknown>
export type HistoryRow = Record<string, Cell>
export interface HistoryResult {
  view: View
  status: string
  snapshotId: string|null
  generatedAt?: string
  sampleScope?: string
  filters: Record<string,string>
  columns: string[]
  rows: HistoryRow[]
  rankingCoverage?: Record<string,number|null>
  dayStatus?: string
  zeroCount?: number
  missingCount?: number
  gaps?: string[]
}
export const columns:Record<string,string> = {
  rank:'排名', date:'业务日', code:'基金代码', status:'状态', netFlow:'净额（元）', turnover:'成交额（元）',
  netEffective:'净额有效键', netExpected:'净额应测键', netCoverage:'净额覆盖', turnoverEffective:'成交有效键',
  turnoverExpected:'成交应测键', turnoverCoverage:'成交覆盖', reasons:'缺口与说明', shares:'份额（份）', nav:'净值（元/份）',
  previousDate:'基期', previousShares:'基期份额（份）', ratio:'折算比例', index:'对应指数', indexCode:'指数代码',
  indexPoints:'指数收盘（点）', indexStatus:'指数状态', indexEvidence:'指数证据', evidence:'来源定位', period:'自然周期起点',
  periodEnd:'自然周期终点', actualStart:'实际起点', actualEnd:'实际终点', clipped:'范围裁切', unfinished:'期末未覆盖',
  composition:'成分可比性', stockDate:'期末检查日', stockStatus:'期末存量状态',
}
export const statuses:Record<string,string> = {
  ok:'有效', missing:'缺失', unknown:'待核', closed:'休市', outside_scope:'范围外', not_applicable:'不适用',
  changed:'成分变动', comparable:'与上期可比', within_period:'仅核本期内部',
}

/** 表格保留接口原始金额字符串；空值显示为短横。证据与列表以文本展示。 */
export function cell(column:string,value:Cell|undefined):string {
  if(value==null) return '—'
  if(typeof value==='boolean') return value?'是':'否'
  if(typeof value==='object') {
    if(Array.isArray(value) && value.every(item=>typeof item==='string')) return value.join('、')||'—'
    return JSON.stringify(value)
  }
  if(typeof value==='number' && column.endsWith('Coverage')) return (value*100).toFixed(2)+'%'
  if(column.endsWith('Status') || column==='status' || column==='composition') return statuses[String(value)]??String(value)
  return String(value)
}

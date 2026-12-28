import Decimal from 'decimal.js'

export interface Metric { amount: string|null; effectiveCount:number; expectedCount:number|null; coverageRate:number|null; status:string }
export interface Summary { snapshotId:string|null; date:string|null; generatedAt:string|null; scope:string; method:string; status:string; gaps?:string[]; sampleScope?:string; netFlow?:Metric; turnover?:Metric }
export interface Row { code:string; index:string[]; netFlow:string|null; turnover:string|null; netApplicable:boolean; turnoverApplicable:boolean }
export interface Page extends Summary { items:Row[]; nextCursor:string|null }
export interface Group { name:string; amount:Decimal|null; count:number }

/** 把元转换为亿元展示。非零微额保留方向，完整元值由标题提供，缺失与零分别表示。 */
export function amount(value:string|null|undefined):string {
  if (value==null) return '—'
  const n=new Decimal(value)
  if (!n.isZero() && n.abs().lt(1000000)) return n.isPositive()?'+<0.01':'−<0.01'
  return (n.gt(0)?'+':'')+n.div(100000000).toFixed(2)
}

/** 按唯一指数分组并用十进制元对账。免测行不计入有效数，全缺组保留空金额。
 * 例如 +30 和 −30 合计为零，有效数仍为二；与汇总不一致时抛错，防止部分分页冒充完整结果。
 */
export function groups(rows:Row[],key:'netFlow'|'turnover',metric:Metric):Group[] {
  const map=new Map<string,Group>()
  for(const row of rows) {
    const name=row.index.length===1?row.index[0]:row.index.length?'多重映射待核':'未映射'
    const group=map.get(name)??{name,amount:null,count:0}
    if ((key==='netFlow'?row.netApplicable:row.turnoverApplicable) && row[key]!=null) {
      group.amount=(group.amount??new Decimal(0)).plus(row[key]!)
      group.count++
    }
    map.set(name,group)
  }
  const all=[...map.values()]
  const count=all.reduce((n,g)=>n+g.count,0)
  const total=all.reduce((n,g)=>n.plus(g.amount??0),new Decimal(0))
  if(count!==metric.effectiveCount || (metric.amount===null ? count!==0 : !total.eq(metric.amount))) throw Error('分组与汇总无法核对')
  return all
}

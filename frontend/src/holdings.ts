import Decimal from 'decimal.js'

export interface Point {
  periodEnd:string
  state:string
  sharesText:string|null
  percentText:string|null
  rank:number|null
  basis:string|null
  evidence:null|{
    start:string, announced:string, published:string|null, precision:string, correction:boolean,
    source:string, platform:string, notice:string, digest:string, url:string|null,
    first?:number, last?:number, section?:string
  }
}
type Endpoint = Point & {fundState:string, fundSharesText:string|null, fundSource:string|null}
export interface Comparison {
  code:string
  name:string
  institution:string
  current:Endpoint
  base:Endpoint
  deltaSharesText:string|null
  conversion:string
}

const states:Record<string,string> = {
  listed:'已列名', absent:'原表未列名', no_table:'无同口径表', missing:'缺少报告',
  pending:'待复核', return:'已退回', revoke:'已撤回', incomplete:'复核不完整', conflict:'版本冲突',
  archive_unavailable:'归档目录不可用', file_changed:'原件已变化', file_missing:'原件缺失'
}
const funds:Record<string,string> = {
  no_batch:'无可用批次', outside:'批次未覆盖', closed:'期末休市', calendar:'日历待核',
  exempt:'免测', quality:'质量待核', missing:'缺少当日值', evidence:'来源待核',
  listing:'上市边界待核', scope:'口径待核', unit:'单位待核', available:'已核'
}

/** 保留小数全部有效位并加千分位，差额正数带加号。例如 0 必须与缺失的破折号可区分。 */
export function amount(text:string|null, signed=false) {
  if (text === null) return '—'
  const value = new Decimal(text)
  const [integer, digits] = value.toFixed().split('.')
  return (signed && value.gt(0) ? '+' : '') + integer.replace(/\B(?=(\d{3})+(?!\d))/g, ',') +
    (digits ? '.' + digits : '')
}

/** 列名时显示原表份数，否则直接给出该端的缺口原因，时间线和主表共用。 */
export function holding(p:Point) {
  return p.sharesText === null ? states[p.state] ?? '待核' : amount(p.sharesText)
}

/** 全体份额只使用独立参考字段，不能拿机构原文数字填补缺失。 */
export function fund(p:Endpoint) {
  if (p.fundSharesText === null) return funds[p.fundState] ?? '待核'
  return amount(p.fundSharesText)
}

/** 以本机构六期最大值缩放柱高，只有绘图比例转浮点，缺口和原文零由文字另行标记。 */
export function height(point:Point, points:Point[]) {
  if (!point.sharesText) return '0%'
  const max = Decimal.max(1, ...points.map(p => {
    // 缺期不参与最大值比较，按非负份额下界处理，图上仍然保留断点。
    return p.sharesText ?? '0'
  }))
  return new Decimal(point.sharesText).div(max).times(100).toNumber() + '%'
}

/** 根据已提交条件生成单只链接，切换代码时由服务端按范围自动选批。 */
export function detailUrl(code:string) {
  const params = new URLSearchParams(location.search)
  params.set('code', code)
  params.delete('snapshotId')
  return '/preview/holdings?' + params
}

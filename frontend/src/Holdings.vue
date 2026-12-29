<script setup lang="ts">
import { onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { useRequests } from './requests'

import HoldingEvidence from './HoldingEvidence.vue'
import { amount, detailUrl, fund, height, holding, type Comparison, type Point } from './holdings'

const sides = ['base','current'] as const

type Filters = {
  asOf:string, code:string, periodEnd:string, compare:string, institution:string, snapshotId:string
}
type Result = {
  filters:Filters, periods:string[], baseEnd:string|null, rows:Comparison[],
  timeline:{name:string, institution:string, points:Point[]}[],
  summary:{total:number,listed:number,undisclosed:number,unavailable:number,comparable:number},
  snapshot:{id:string,createdAt:string}|null
}

const {busy, errors, get, run} = useRequests()
const view = ref<Result>()
const periods = ref<string[]>([])
const form = reactive<Filters>({asOf:'',code:'',periodEnd:'',compare:'previous',institution:'',snapshotId:''})

/** 从地址恢复已提交筛选，刷新、浏览器后退及失败重试均保留原始参数。
 * 不在客户端消除重复参数，错误链接交由服务端给出一致的提示。
 */
function restore() {
  const params = new URLSearchParams(location.search)
  for (const key of Object.keys(form) as (keyof Filters)[]) {
    form[key] = params.get(key) ?? (key === 'compare' ? 'previous' : '')
  }
  view.value = undefined
  void run('archive',
    /** 同一轮请求读取两期及全部证据，快速切换会取消上一轮。 */
    signal => get<Result>('holdings?' + params, signal),
    /** 只发布当前轮次，并把默认上海截止日写入链接，隔日刷新仍可核对。 */
    data => {
      view.value = data
      periods.value = data.periods
      if (!params.has('asOf')) {
        form.asOf = data.filters.asOf
        params.set('asOf', form.asOf)
        history.replaceState(null, '', location.pathname + '?' + params)
      }
    })
}

/** 表单只在确认后提交。范围变动清除之前显式固定的摘要，允许服务端重新匹配。 */
function submit() {
  const params = new URLSearchParams()
  for (const [key, value] of Object.entries(form)) {
    if (value) params.set(key, value)
  }
  // 只有保留原摘要时才自动解除绑定。用户新填的摘要由接口检查范围并明确报错。
  const old = new URLSearchParams(location.search)
  if (params.get('snapshotId') === old.get('snapshotId')) {
    for (const key of ['code','asOf','periodEnd','compare']) {
      if ((params.get(key) ?? '') !== (old.get(key) ?? (key === 'compare' ? 'previous' : ''))) {
        params.delete('snapshotId')
      }
    }
  }
  // 重试同一地址不增加历史条目，确保后退一次即可回到上一个筛选。
  if (params.toString() !== old.toString()) history.pushState(null, '', location.pathname + '?' + params)
  restore()
}

onMounted(() => {
  // 地址作为已提交条件的唯一来源，避免后退时误用尚未提交的输入。
  document.title = '机构持仓档案 · ETF Tracker'
  window.addEventListener('popstate', restore)
  restore()
})
onBeforeUnmount(() => {
  // 离开档案页面后不再处理其他页面的导航。
  window.removeEventListener('popstate', restore)
})
</script>

<template>
  <div class="shell holdings">
    <header><a class="brand" href="/preview/home">ETF Tracker</a>
      <nav><a href="/preview/history">历史分析</a><a href="/preview/status">数据状态</a></nav>
    </header>
    <main>
      <h1>机构持仓档案</h1>
      <p>按当前核实的原文回看当时公开信息。上海自然日结束后可查，后续纠错和撤回会影响回看结果。</p>
      <form class="filters" @submit.prevent="submit">
        <label>公开截止日<input v-model="form.asOf" type="date"></label>
        <label>ETF 代码<input v-model.trim="form.code" placeholder="全部代码" inputmode="numeric" pattern="[0-9]{6}" maxlength="6"></label>
        <label>机构<select v-model="form.institution" aria-label="机构">
          <option value="">两家分别列出</option><option value="huijin_inv">汇金投资</option>
          <option value="huijin_am">汇金资管</option>
        </select></label>
        <label>报告期末<input v-model="form.periodEnd" type="date" list="periods">
          <datalist id="periods"><option v-for="day in periods" :key="day" :value="day"/></datalist>
        </label>
        <label>比较方式<select v-model="form.compare">
          <option value="previous">相邻半年期</option><option value="yearAgo">上年同期</option>
        </select></label>
        <button type="submit">查询档案</button>
        <details><summary>参考批次 · {{ form.snapshotId ? '指定' : '自动' }}</summary>
          <label>冻结摘要<input v-model.trim="form.snapshotId" placeholder="留空自动选择" size="64"></label>
        </details>
      </form>
      <p class="meta">报告期末留空时使用最近可见期末。指定批次只固定基金参考列，切换日期、代码或比较方式后自动重选。</p>
      <p v-if="busy.archive" role="status">正在核对原件…</p>
      <p v-else-if="errors.archive" role="alert">{{ errors.archive }} <button @click="restore">重试</button></p>
      <template v-else-if="view">
        <section class="totals" aria-label="披露覆盖">
          <div><strong>{{ view.summary.total }}</strong>两期机构与 ETF 组合</div>
          <div><strong>{{ view.summary.listed }}</strong>本期列名</div>
          <div><strong>{{ view.summary.undisclosed }}</strong>已核未披露</div>
          <div><strong>{{ view.summary.unavailable }}</strong>缺报或待核</div>
          <div><strong>{{ view.summary.comparable }}</strong>可算原表差</div>
        </section>
        <h2>{{ view.baseEnd ?? '暂无基期' }} → {{ view.filters.periodEnd ?? '暂无报告' }}</h2>
        <p class="meta">截至 {{ view.filters.asOf }} 公开 · {{ view.filters.code ?? '全部代码' }} · 单位为份。原表差未复权，不能推断交易、清仓或盈亏。</p>
        <p v-if="view.snapshot" class="batch">{{ view.filters.snapshotId ? '指定' : '自动' }}参考批次 · {{ view.snapshot.createdAt }}
          <code>{{ view.snapshot.id }}</code></p>
        <p v-else class="batch">暂无覆盖两期的参考批次，折算信息未核全。</p>
        <p v-if="!view.rows.length" role="status">所选两期暂无公开报告，请调整筛选。</p>
        <table v-else class="compare" aria-label="持仓对照">
          <thead>
            <tr><th rowspan="2" scope="col">ETF / 机构</th><th colspan="3" scope="colgroup">机构持有份额</th>
              <th class="reference" colspan="2" scope="colgroup">基金全体份额 · 参考</th></tr>
            <tr><th>基期 {{ view.baseEnd }}</th><th>本期 {{ view.filters.periodEnd }}</th>
              <th>原表份额差</th><th class="reference">基期 {{ view.baseEnd }}</th>
              <th class="reference">本期 {{ view.filters.periodEnd }}</th></tr>
          </thead>
          <tbody v-for="row in view.rows" :key="row.code+row.institution">
            <tr class="values">
              <th scope="row"><a :href="detailUrl(row.code)">{{ row.code }}</a>{{ row.name }}</th>
              <td v-for="side in sides" :key="side">
                <small>机构持有 · {{ row[side].periodEnd }}</small>{{ holding(row[side]) }}
              </td>
              <td class="delta"><small>原表份额差</small>{{ amount(row.deltaSharesText,true) }}
                <span v-if="row.deltaSharesText === null">不可比</span></td>
              <td class="reference" v-for="side in sides" :key="'fund'+side">
                <small>基金全体 · {{ row[side].periodEnd }}</small>{{ fund(row[side]) }}
                <span v-if="row[side].fundSource">{{ row[side].fundSource === 'sse' ? '上交所' : '深交所' }}</span>
              </td>
            </tr>
            <tr><td colspan="6" class="trace">
              <div :class="{warning:row.conversion==='risk'}">
                {{ row.conversion === 'risk' ? '份额口径可能变化 · 有折算或待核事件' : '折算信息未核全' }}
              </div>
              <details>
                <summary>核对两期原文</summary>
                <div class="sources">
                  <HoldingEvidence :point="row.base" title="基期"/>
                  <HoldingEvidence :point="row.current" title="本期"/>
                </div>
              </details>
            </td></tr>
          </tbody>
        </table>
        <section v-if="view.timeline.length" class="track">
          <h2>{{ view.filters.code }} · 六期披露轨迹</h2>
          <p class="meta">按半年期排列，各机构独立缩放。× 表示缺口，0 表示原文明列零份。</p>
          <div class="series">
            <section v-for="series in view.timeline" :key="series.institution">
              <h3>{{ series.name }}</h3>
              <div class="bars" aria-hidden="true">
                <div v-for="point in series.points" :key="point.periodEnd">
                  <b v-if="point.sharesText === null">×</b>
                  <b v-else-if="amount(point.sharesText)==='0'">0</b>
                  <i v-else :style="{height:height(point,series.points)}"></i>
                  <small>{{ point.periodEnd.slice(2,7) }}</small>
                </div>
              </div>
              <table :aria-label="series.name+'六期明细'">
                <thead><tr><th>期末</th><th>公告日</th><th>份额或状态</th></tr></thead>
                <tbody><tr v-for="point in series.points" :key="point.periodEnd">
                  <th scope="row">{{ point.periodEnd }}</th><td>{{ point.evidence?.announced ?? '—' }}</td>
                  <td>{{ holding(point) }}</td>
                </tr></tbody>
              </table>
            </section>
          </div>
        </section>
      </template>
    </main>
  </div>
</template>

<style scoped>
.holdings{font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
h1+p,.meta{color:#506b7c;font-size:14px;line-height:1.7}
h2{font-size:24px;margin:32px 0 0;font-weight:600}
.filters{padding:20px;background:#fff;border-top:3px solid #39718a;margin-bottom:8px;font-size:14px}
.filters input:not([size]){width:155px}
.filters details{width:100%}
details label{margin-top:12px}
button{background:#234f67;color:white;border-color:#234f67}
summary{cursor:pointer;color:#245f80;font-weight:550;width:fit-content}
summary:focus-visible{outline:3px solid #2187ac;outline-offset:3px}
.totals{display:grid;grid-template-columns:1.45fr repeat(4,1fr);margin:28px 0;color:#536e7d;font-size:14px}
.totals div{padding-left:22px;border-left:1px solid #bdced7}
.totals div:first-child{padding-left:0;border:none}
strong{display:block;color:#183c51;font-size:32px;font-weight:550;margin-bottom:5px}
.batch{font-size:13px;line-height:1.8;color:#345767}code{display:block}
.compare{table-layout:fixed;background:white;margin:20px 0}
.compare thead{background:#22495f;color:#fff;font-size:13px}
.compare thead th{text-align:center;border-color:#507285}
.compare thead .reference{background:#386476}
.compare th:first-child[rowspan]{width:21%}
.values th,.values td{padding:18px 12px 10px;border:none}
.values td{font-size:17px}
.values th a{display:block;font-size:17px;font-weight:600;margin-bottom:5px}
.values .reference{background:#f2f8fa;font-size:15px}
.values small{display:none}
.values span{display:block;font-size:12px;color:#506777;margin-top:3px}
.delta{font-weight:650}
.trace{text-align:left;padding:7px 12px 15px;font-size:13px}
.trace>div{float:right;color:#536e7d}
.trace .warning{color:#844514;background:#fff1d9;padding:3px 8px;font-weight:550}
.sources,.series{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px;margin-top:18px;clear:both}
.series section{background:white;padding:18px}
.series h3{font-size:16px;margin:0}
.series table{table-layout:fixed}
.bars{height:100px;display:flex;margin:22px 0 28px;border-bottom:1px solid #b0c8d3}
.bars div{flex:1;display:flex;align-items:end;justify-content:center;position:relative}
.bars i{background:#367995;width:38%;min-height:2px}
.bars b,.bars small{font-size:12px;color:#506b7c}
.bars small{position:absolute;bottom:-20px}
@media(max-width:960px){
  .compare,.compare tbody,.compare tr,.compare th,.compare td{display:block;width:100%}
  .compare thead{position:absolute;clip-path:inset(50%);width:1px;height:1px;overflow:hidden}
  .compare{background:none}
  .compare tbody{background:white;margin-bottom:18px;border-top:3px solid #39718a}
  .values small{display:block;text-align:left;color:#506777;font-size:12px}
  .compare .values td{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:12px;font-size:15px}
  .values small{flex:0 0 145px;margin-right:auto}
  .values th a{display:inline-block;margin-right:12px}
  .trace>div{float:none;margin:8px 0 14px}
  .series,.sources{grid-template-columns:minmax(0,1fr)}
}
@media(max-width:650px){
  nav{font-size:12px;gap:9px}.brand{font-size:18px}
  .filters{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px 8px;padding:14px}
  .filters input:not([size]),.filters select{width:100%;padding:8px 4px}
  .filters details{grid-column:1/-1;min-width:0}
  .totals{grid-template-columns:1fr 1fr;gap:14px;font-size:13px}
  .totals div{padding:0;border:0}
  .totals div:first-child{grid-column:1/-1;border-bottom:1px solid #c4d5dd;padding-bottom:8px}
  strong{font-size:24px}h2{font-size:19px}
  .series section{padding:12px}.series th,.series td{font-size:12px;padding:12px 2px}
}
</style>

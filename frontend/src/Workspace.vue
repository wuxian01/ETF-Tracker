<script setup lang="ts">
import { ref, reactive, computed, onMounted, onBeforeUnmount } from 'vue'
import Decimal from 'decimal.js'
import { amount, type Summary } from './model'
import { windowMetric, shares, shanghai, label, type Catalogue, type SnapshotInfo, type Series, type DataStatus, type Day } from './detail-model'
import { useRequests } from './requests'
import SeriesChart from './SeriesChart.vue'

const isStatus=location.pathname.includes('/preview/status')
const code=ref(decodeURIComponent(location.pathname.split('/').pop()??''))
const form=reactive({snapshotId:'',date:'',start:'',end:'',scope:'track',method:'v2'})
const catalogue=ref<SnapshotInfo[]>([]), cursor=ref<string|null>(null)
const series=ref<Series|null>(null), historical=ref<Summary|null>(null), live=ref<DataStatus|null>(null)
let lastHistory:{form:typeof form;code:string}|undefined
const validation=ref(''), mode=ref<'flow'|'shares'>('flow')
const requests=useRequests()
// 元数据仅提供批次边界，历史金额和成分始终由查询响应确定。
const metadata=computed(()=>catalogue.value.find(r=>r.snapshotId===form.snapshotId))
// 选日卡片直接读取同批已加载行，空值日不会借用相邻有值日期。
const selected=computed(()=>series.value?.items.find(r=>r.date===form.date))
// 范围外、休市及未知登记行没有可用贡献，卡片应保持空值。
const item=computed(()=>selected.value?.item)
// 窗口始终以所选业务日为终点，未知日历参与完整度判断。
const previous=computed(()=>series.value?.items.filter(d=>d.date<form.date && d.status!=='closed').at(-1))
const windows=computed(()=>[1,5,20].map(n=>({size:n,...windowMetric(series.value?.items??[],form.date,n)})))

/** 从地址恢复全部筛选条件。显式非法参数保留到验证阶段，避免静默替换分享链接。 */
function restore() {
  const params=new URLSearchParams(location.search)
  for(const key of Object.keys(form) as (keyof typeof form)[]) form[key]=params.get(key)??(key==='scope'?'track':key==='method'?'v2':'')
  if(!isStatus) code.value=decodeURIComponent(location.pathname.split('/').pop()??'')
}

/** 目录是事后管理元数据，只有用户未指定参数时才以第一批填充默认范围。 */
function defaults() {
  const batch=metadata.value
  if(!batch) return
  form.start ||= batch.start
  form.end ||= batch.end
  // 未选日时优先显示已确认开市日，收到序列后进一步解析，目录本身不伪造日历。
  form.date ||= form.end
}

/** 请求一个目录页，用户手动续页另计。固定 ID 不在首屏目录也允许直接查询。 */
async function loadCatalogue(more=false) {
  const token=more?cursor.value:null
  await requests.run('catalogue',signal=>requests.get<Catalogue>('snapshots'+(token?'?cursor='+encodeURIComponent(token):''),signal),data=>{
    catalogue.value=more?[...catalogue.value,...data.items]:data.items
    cursor.value=data.nextCursor
    if(!form.snapshotId && data.items.length) form.snapshotId=data.items[0].snapshotId
    defaults()
  })
}

/** 固定快照、范围、方法和业务日期写入地址；replace 用于首次解析，push 用于用户选择。 */
function save(replace=false) {
  const params=new URLSearchParams({...form})
  const path=isStatus?'/preview/status':'/preview/instruments/'+encodeURIComponent(code.value)
  history[replace?'replaceState':'pushState']({},'',path+'?'+params)
}

/** 检查批次与日期约束；选日扩展区间时仍不得越过批次边界或 366 日上限。 */
function valid() {
  validation.value=''
  if(!form.snapshotId) return false
  if(form.scope!=='track' && form.scope!=='observe' && form.scope!=='current' || form.method!=='v2') {
    validation.value='范围或方法无效'; return false
  }
  const dates=[form.start,form.end,form.date]
  if(dates.some(d=>!/^\d{4}-\d{2}-\d{2}$/.test(d) || Number.isNaN(Date.parse(d)))) {
    validation.value='请选择有效日期'; return false
  }
  const batch=metadata.value
  if(form.start>form.end || (Date.parse(form.end)-Date.parse(form.start))/86400000>=366 ||
    batch && (form.start<batch.start || form.end>batch.end)) {
    validation.value='范围超出可用批次或 366 天，请重新选择'; return false
  }
  return true
}

/** 读取当前选中的历史模块，局部重试时用本次生成的参数副本，避免迟到结果混批。 */
async function loadHistory() {
  requests.cancel('history')
  series.value=null; historical.value=null
  if(!valid()) return
  const fixed={...form}, fixedCode=code.value
  lastHistory={form:fixed,code:fixedCode}
  await requests.run('history',async signal=>{
    if(isStatus) return requests.get<Summary>('summary?'+new URLSearchParams({
      date:fixed.date,snapshotId:fixed.snapshotId,scope:fixed.scope,method:fixed.method}),signal)
    return requests.get<Series>('instruments/'+encodeURIComponent(fixedCode)+'/series?'+new URLSearchParams({
      start:fixed.start,end:fixed.end,snapshotId:fixed.snapshotId,scope:fixed.scope,method:fixed.method}),signal)
  },data=>{
    if(data.snapshotId && (data.snapshotId!==fixed.snapshotId || data.scope!==fixed.scope || data.method!==fixed.method)) {
      requests.errors.history='批次不一致，请重试'; return
    }
    if(isStatus && data.date!==fixed.date || !isStatus && (
      (data as Series).code!==fixedCode || (data as Series).start!==fixed.start || (data as Series).end!==fixed.end)) {
      requests.errors.history='查询条件不一致，请重试'; return
    }
    if(isStatus) historical.value=data as Summary
    else {
      series.value=data as Series
      // 首次缺省选日落在休市时，以此批最近已确认开市日代替；显式选日始终保留。
      if(!new URLSearchParams(location.search).has('date')) {
        const latest=series.value.items.filter(d=>d.status==='open').at(-1)
        if(latest) form.date=latest.date
      }
    }
    save(true)
  })
}

/** 重试失败模块时恢复请求时的筛选副本，未提交的编辑不能改变原批次。 */
async function retryHistory() {
  if(lastHistory) {
    Object.assign(form,lastHistory.form)
    code.value=lastHistory.code
  }
  await loadHistory()
}

/** 当前任务与历史批次分别刷新，实时状态失败不会清空历史贡献。 */
async function loadLive() {
  await requests.run('live',signal=>requests.get<DataStatus>('data-status',signal),data=>{ live.value=data })
}

/** 应用筛选器。选日可扩展当前区间，但最终仍经过批次与日期上限验证。 */
async function apply() {
  if(form.date<form.start) form.start=form.date
  if(form.date>form.end) form.end=form.date
  if(valid()) { save(); await loadHistory() }
}

/** 切换批次后把范围复位到该批边界，所选日仍位于同一批次内。 */
async function changeBatch() {
  const batch=metadata.value
  if(batch) {
    form.start=batch.start
    form.end=batch.end
    form.date=batch.end
    if(!isStatus && !batch.codes.includes(code.value)) code.value=batch.codes[0]??code.value
  }
  await apply()
}

/** 图表和表格共用选日。已加载区间内点击只更新地址和卡片，不增加 HTTP 请求。 */
function selectDay(day:string) {
  form.date=day
  save()
}

/** 折算后份额变化以份计算，例如 100 份折为 200，再增至 210，变化为 10。 */
function delta() {
  const current=item.value
  if(selected.value?.status!=='open' || !current || current.shares==null || current.previousShares==null || current.ratio==null) return null
  return new Decimal(current.shares).minus(new Decimal(current.previousShares).times(current.ratio)).toString()
}

/** 只把明确的数值用于红绿表达，空值和零保留中性样式。 */
function direction(value:string|null|undefined) {
  return value==null?'':new Decimal(value).gt(0)?'positive':new Decimal(value).lt(0)?'negative':''
}

/** 浏览器后退恢复全部参数并重新读取历史模块，实时模块不随历史日变化。 */
function back() { restore(); defaults(); loadHistory() }
onMounted(async()=>{
  // 初始化最多目录、历史、实时各一次，已固定摘要时也可直接分享。
  restore()
  if(isStatus) loadLive()
  await loadCatalogue()
  await loadHistory()
  window.addEventListener('popstate',back)
})
onBeforeUnmount(()=>{ /* composable 会取消各通道请求，组件仅回收历史监听。 */ window.removeEventListener('popstate',back) })
</script>

<template>
<div class="shell workspace">
  <header><a class="brand" href="/preview/home">ETF 观察</a><nav><a href="/preview/home">首页</a><a href="/preview/status">数据状态</a><a :href="isStatus?'/legacy#status':'/legacy#etf'">旧版页面</a></nav></header>
  <main>
    <h1>{{ isStatus?'数据状态':code+' 详情' }}</h1>
    <p>历史数据以选定批次回溯，金额为 ETF 整体申赎估算。机构标签仅表示历史披露关系。</p>
    <p v-if="requests.errors.catalogue" role="alert">{{ requests.errors.catalogue }} <button @click="loadCatalogue()">重试目录</button></p>
    <form class="filters" @submit.prevent="apply">
      <label>冻结批次<select v-model="form.snapshotId" @change="changeBatch"><option value="">选择批次</option><option v-if="form.snapshotId && !metadata" :value="form.snapshotId">{{ form.snapshotId }}</option><option v-for="batch in catalogue" :key="batch.snapshotId" :value="batch.snapshotId">{{ batch.start }} 至 {{ batch.end }} · {{ batch.snapshotId.slice(0,8) }} · {{ batch.sampleScope==='sample'?'试点':'全池' }}</option></select></label>
      <button v-if="cursor" type="button" @click="loadCatalogue(true)">更多批次</button>
      <label v-if="!isStatus">基金代码<input v-model="code" list="codes" required><datalist id="codes"><option v-for="c in metadata?.codes" :key="c" :value="c"/></datalist></label>
      <label>业务日<input v-model="form.date" type="date" required></label>
      <template v-if="!isStatus"><label>区间开始<input v-model="form.start" type="date" required></label><label>区间结束<input v-model="form.end" type="date" required></label></template>
      <label>范围<select v-model="form.scope"><option value="track">历史跟踪池</option><option value="observe">观察池</option><option value="current">以该批当前池回溯</option></select></label>
      <button type="submit">查询历史</button>
    </form>
    <p class="meta">批次目录用于事后回溯，历史成分按业务日核验。</p>
    <p v-if="metadata" class="meta">可用范围 {{ metadata.start }} 至 {{ metadata.end }} · 批次生成 {{ shanghai(metadata.generatedAt) }}（上海）</p>
    <p v-if="!catalogue.length && !requests.busy.catalogue && !requests.errors.catalogue && !form.snapshotId" role="status">暂无适用批次</p>
    <p v-if="validation" role="alert">{{ validation }} <a href="/preview/status">重新选批次</a></p>
    <p v-if="requests.busy.history" role="status">正在读取历史批次…</p>
    <p v-if="requests.errors.history" role="alert">{{ requests.errors.history }} <button @click="retryHistory">重试历史</button></p>

    <template v-if="!isStatus && series">
      <p v-if="series.status==='no_data'">暂无适用批次</p>
      <template v-else>
        <p class="meta">批次生成 {{ shanghai(series.generatedAt) }}（上海）</p>
        <p>所选日 {{ form.date }} · {{ label(selected?.status??'unknown') }} · {{ series.sampleScope==='sample'?'试点样本':'全池批次' }}</p>
        <section class="metrics">
          <article><h2>所选日净申赎估算</h2><div class="number" :class="direction(item?.netFlow)" :title="(item?.netFlow??'缺失')+' 元'">{{ amount(item?.netFlow) }}<small>亿元</small></div><p>{{ item?.reasons.join('、') }}</p></article>
          <article><h2>所选日成交额</h2><div class="number" :class="direction(item?.turnover)" :title="(item?.turnover??'缺失')+' 元'">{{ amount(item?.turnover) }}<small>亿元</small></div><p>指数 {{ item?.index.join('、')||'未映射' }} · 历史报价未提供</p></article>
        </section>
        <dl class="facts"><div><dt>份额（亿份）</dt><dd :title="(item?.shares??'缺失')+' 份'">{{ shares(item?.shares) }}</dd></div><div><dt>可比份额变化（亿份）</dt><dd>{{ shares(delta()) }}</dd></div><div><dt>单位净值（元/份）</dt><dd>{{ item?.nav??'缺失' }}</dd></div><div><dt>可比基期</dt><dd>{{ item?.previousDate??'缺失' }}</dd></div><div><dt>基期份额（份）</dt><dd>{{ item?.previousShares??'缺失' }}</dd></div><div><dt>折算比例</dt><dd>{{ item?.ratio??'待核' }}</dd></div></dl>
        <p>上一序列日期 {{ previous?.date??'历史不足' }} · 净申赎 {{ amount(previous?.item?.netFlow) }} 亿元</p>
        <p v-for="w in windows" :key="w.size">近 {{ w.size }} 日净申赎 {{ amount(w.amount) }} 亿元 · 有效 {{ w.effectiveCount }} / {{ w.expectedCount??'应测待核' }} 日 · {{ w.full?'窗口完整':'历史不足或日历待核' }}（已确认 {{ w.knownDays }} 个开市日）</p>
        <p>区间已知合计 {{ amount(series.totals?.netFlow.amount) }} 亿元 · 有效 {{ series.totals?.netFlow.effectiveCount }} / {{ series.totals?.netFlow.expectedCount??'应测待核' }} 日</p>
        <label>图表内容 <select v-model="mode"><option value="flow">净申赎与成交额</option><option value="shares">份额与净值</option></select></label>
        <SeriesChart :items="series.items" :date="form.date" :mode="mode" @select="selectDay"/>
        <div class="table-scroll"><table><caption>逐日明细（空值保留缺失）</caption><thead><tr><th>业务日</th><th>状态</th><th>份额（亿份）</th><th>净值（元/份）</th><th>净额（亿元）</th><th>成交额（亿元）</th></tr></thead><tbody><tr v-for="day in series.items" :key="day.date"><th><button @click="selectDay(day.date)">{{ day.date }}</button></th><td>{{ label(day.status) }}</td><td>{{ shares(day.item?.shares) }}</td><td>{{ day.item?.nav??'缺失' }}</td><td :class="direction(day.item?.netFlow)">{{ amount(day.item?.netFlow) }}</td><td>{{ amount(day.item?.turnover) }}</td></tr></tbody></table></div>
        <section><h2>所选日来源定位</h2><p v-if="!item || !Object.keys(item.evidence).length">来源缺失</p><dl v-else class="evidence"><template v-for="(value,name) in item.evidence" :key="name"><dt>{{ name }}</dt><dd>{{ typeof value==='string'?value:JSON.stringify(value) }}</dd></template></dl></section>
      </template>
    </template>

    <template v-if="isStatus">
      <section v-if="historical"><h2>历史批次覆盖 · {{ historical.date }}</h2><p>批次生成 {{ shanghai(historical.generatedAt) }}（上海）</p><p>{{ historical.status==='no_data'?'暂无适用批次':label(historical.status) }}</p><p v-for="field in (['netFlow','turnover'] as const)" :key="field">{{ field==='netFlow'?'净申赎估算':'成交额' }} {{ amount(historical[field]?.amount) }} 亿元 · 有效 {{ historical[field]?.effectiveCount??'—' }} / {{ historical[field]?.expectedCount??'应测待核' }} 只</p><p v-if="historical.gaps?.length">主要缺口 {{ historical.gaps.join('、') }}</p></section>
      <section><div class="section-head"><h2>当前运行状态</h2><button @click="loadLive">刷新当前状态</button></div>
        <p v-if="requests.busy.live">正在检查当前状态…</p>
        <p v-if="requests.errors.live" role="alert">{{ requests.errors.live }} <button @click="loadLive">重试当前状态</button></p>
        <template v-if="live">
          <p>检查时间 {{ shanghai(live.checkedAt) }}（上海） · 收盘截止日 {{ live.cutoffDate }}</p>
          <p>两市应有日期 <span v-for="(day,market) in live.markets" :key="market">{{ market }} {{ day??'待核' }}　</span></p>
          <p>字段键数 <span v-for="(count,state) in live.counts" :key="state">{{ label(state) }} {{ count }}　</span></p>
          <div class="table-scroll"><table><caption>当前逐代码字段新鲜度</caption><thead><tr><th>代码 / 字段</th><th>最新日</th><th>应有日</th><th>滞后交易日</th><th>状态</th></tr></thead><tbody><tr v-for="row in live.items" :key="row.code+row.field"><th>{{ row.code }} / {{ row.field }}</th><td>{{ row.latestDate??'缺失' }}</td><td>{{ row.expectedDate??'待核' }}</td><td>{{ row.lagDays??'待核' }}</td><td>{{ label(row.status) }}</td></tr></tbody></table></div>
          <h2>最近任务 · 返回窗口 {{ live.runs.length }} 条</h2><p><span v-for="(count,state) in live.runCounts" :key="state">{{ label(state) }} {{ count }}　</span></p>
          <p v-if="!live.runs.length">暂无采集任务</p>
          <div class="table-scroll"><table><caption>当前采集日志，时间均为上海时区</caption><thead><tr><th>任务 / 来源</th><th>所属日</th><th>状态 / 行数</th><th>起止时间</th><th>说明</th></tr></thead><tbody><tr v-for="run in live.runs" :key="run.id"><th>{{ run.job }} / {{ run.source }}</th><td>{{ run.target_date }}</td><td>{{ label(run.status) }} / {{ run.rows??'—' }}</td><td>{{ shanghai(run.started_at) }}<br>{{ run.finished_at?shanghai(run.finished_at):'未结束' }}</td><td>{{ run.note??'—' }}</td></tr></tbody></table></div>
        </template>
      </section>
    </template>
  </main>
</div>
</template>

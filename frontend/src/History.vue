<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { type Catalogue, type SnapshotInfo, shanghai } from './detail-model'
import { cell, columns, views, type HistoryResult, type HistoryRow, type View } from './history-model'
import { useRequests } from './requests'
import HistoryChart from './HistoryChart.vue'

const form=reactive({view:'ranking' as View,scope:'track',method:'v2',snapshotId:'',
  start:'',end:'',order:'inflow',code:'',grain:'month'})
const result=ref<HistoryResult|null>(null)
const catalogue=ref<SnapshotInfo[]>([]), cursor=ref<string|null>(null), page=ref(0)
const ready=ref(false), exported=ref('')
const network=useRequests()
const batch=computed(()=>catalogue.value.find(entry=>entry.snapshotId===form.snapshotId))
const rows=computed(()=>result.value?.rows.slice(page.value*50,(page.value+1)*50)??[])
const pages=computed(()=>Math.ceil((result.value?.rows.length??0)/50))

/** 恢复 URL 中的筛选参数。显式快照即使不在目录首屏也可直接回放。 */
function restore() {
  const params=new URLSearchParams(location.search)
  const view=params.get('view') as View|null
  form.view=view && Object.hasOwn(views,view)?view:'ranking'
  for(const key of ['snapshotId','start','end','code'] as const) form[key]=params.get(key)??''
  form.order=params.get('order')??'inflow'
  form.grain=params.get('grain')??'month'
  form.scope=params.get('scope')??'track'
  form.method=params.get('method')??'v2'
}

/** 以批次末日为默认日期。日级区间默认 30 天，始终落在用户选择的批次范围。 */
function defaults(pickLatest=true) {
  const info=batch.value??catalogue.value[0]
  if(!info) return
  if(pickLatest && !form.snapshotId && !form.start && !form.end) form.snapshotId=info.snapshotId
  // 分享链接未请求快照时交给服务端按完整覆盖区间选择。
  form.end ||= info.end
  if(!form.start) {
    const recent=new Date(Date.parse(form.end)-29*86400000).toISOString().slice(0,10)
    form.start=form.view==='ranking'?form.end:recent>info.start?recent:info.start
  }
  if(form.view==='instrument' && !form.code) form.code=info.codes[0]??''
}

/** 目录按用户操作续页，已有摘要可在目录的分页范围外查询。 */
async function loadCatalogue(more=false) {
  const current=more?cursor.value:null
  await network.run('catalogue',signal=>network.get<Catalogue>('snapshots'+(current?'?cursor='+encodeURIComponent(current):''),signal),data=>{
    catalogue.value=more?[...catalogue.value,...data.items]:data.items
    cursor.value=data.nextCursor
  })
}

/** 仅发送视图支持的筛选器，避免隐藏参数污染查询和下载语义。 */
function filters():URLSearchParams {
  const query=new URLSearchParams({view:form.view,start:form.start,end:form.view==='ranking'?form.start:form.end,
    scope:form.scope,method:form.method})
  if(form.snapshotId) query.set('snapshotId',form.snapshotId)
  if(form.view==='ranking') query.set('order',form.order)
  if(form.view==='period') query.set('grain',form.grain)
  if(form.view==='instrument' || form.view==='period' && form.code) query.set('code',form.code)
  return query
}

let lastQuery:URLSearchParams|undefined
/** 从固定参数取当前视图。迟到响应由请求通道取消，刷新及重试复用实际查询。 */
async function load(query=filters(),push=false) {
  lastQuery=new URLSearchParams(query)
  const pathname='/preview/history'
  if(push) history.pushState({},'',pathname+'?'+query)
  network.cancel('export')
  exported.value=''
  if(!query.get('start') || !query.get('end')) {
    network.cancel('analysis')
    result.value=null
    return
  }
  await network.run('analysis',signal=>network.get<HistoryResult>('history?'+query,signal),data=>{
    const supplied=query.get('snapshotId')
    let mismatch=Boolean(supplied && data.snapshotId!==supplied)
    query.forEach((value,key)=>{
      // 除隐式选择的批次外，所有返回条件须与原请求一致。
      if(key!=='snapshotId' && data.filters[key]!==value) mismatch=true
    })
    if(mismatch) {
      network.errors.analysis='查询结果与所选条件不一致，请重试'
      return
    }
    result.value=data
    page.value=0
    if(data.snapshotId) {
      form.snapshotId=data.snapshotId
      query.set('snapshotId',data.snapshotId)
      lastQuery=new URLSearchParams(query)
    }
    history.replaceState({},'',pathname+'?'+query)
  })
}

/** 切换视图时保留适用筛选，其余条件由该视图默认值补齐。 */
function changeView(view:View) {
  if(view!==form.view && (view==='period' || view==='instrument')) form.code=''
  form.view=view
  defaults()
  load(filters(),true)
}

/** 首次选择一个批次时调整日期，避免之前的区间提交到新的快照边界。 */
function changeBatch() {
  form.start=''; form.end=''
  if(form.view==='instrument' && form.code && !batch.value?.codes.includes(form.code)) form.code=''
  defaults(false)
  load(filters(),true)
}

/** 下载当前已呈现结果的完整筛选范围，忽略控件里尚未提交的更改与表格分页。 */
async function download(format:'csv'|'xlsx') {
  const source=result.value
  if(!source?.snapshotId || !source.rows.length) return
  const query=new URLSearchParams({...source.filters,snapshotId:source.snapshotId,format})
  exported.value=''
  await network.run('export',async signal=>{
    const response=await fetch('/api/v2/history/export?'+query,{signal})
    if(!response.ok) throw Error(response.status===409?'没有可下载的数据':'文件生成失败，请重试')
    return response.blob()
  },blob=>{
    // 响应完整后才触发浏览器下载，保留图表和表格，延迟释放 Blob 让浏览器读取。
    const url=URL.createObjectURL(blob)
    const link=document.createElement('a')
    link.href=url
    link.download='etf-'+source.view+'-'+source.filters.start+'-'+source.filters.end+'.'+format
    link.click()
    setTimeout(()=>URL.revokeObjectURL(url),1000)
    exported.value='已开始下载 '+format.toUpperCase()
  })
}

/** 为代码构造固定摘要、日期和口径的单只详情链接。缺代码或日期时留在历史页。 */
function detail(row:HistoryRow) {
  const date=String(row.date??''), code=String(row.code??'')
  if(!date || !code || !result.value?.snapshotId) return ''
  const query=new URLSearchParams({date,start:date,end:date,snapshotId:result.value.snapshotId,
    scope:result.value.filters.scope,method:result.value.filters.method})
  return '/preview/instruments/'+encodeURIComponent(code)+'?'+query
}

/** 点击有详情链接的热力格导航，表格提供同一目的地以支持键盘操作。 */
function openCell(row:HistoryRow) {
  const target=detail(row)
  if(target) location.assign(target)
}

/** 后退或前进时使用地址栏保存的快照和筛选恢复视图。 */
function back() {
  restore()
  defaults()
  load()
}
onMounted(async()=>{
  // 先取得批次目录，随后只请求可见视图，其他图形模块按需加载。
  restore()
  window.addEventListener('popstate',back)
  await loadCatalogue()
  defaults()
  await load()
  ready.value=true
})
onBeforeUnmount(()=>{
  // API 请求由 useRequests 各自取消，这里只回收浏览器历史监听。
  window.removeEventListener('popstate',back)
})
</script>

<template>
<div class="shell history-page">
  <header><a class="brand" href="/preview/home">ETF 观察</a><nav><a href="/preview/home">首页预览</a><a href="/preview/status">数据状态</a><a href="/legacy">旧版看板</a></nav></header>
  <main>
    <h1>历史分析</h1>
    <p class="meta">净申赎为 ETF 整体估算。选定批次后，历史查询与下载使用同一份数据。</p>
    <nav class="history-tabs" aria-label="历史分析视图">
      <button v-for="(name,key) in views" :key="key" type="button" :aria-pressed="form.view===key" @click="changeView(key)">{{ name }}</button>
    </nav>
    <form class="filters" @submit.prevent="load(filters(),true)">
      <label>冻结批次<select v-model="form.snapshotId" @change="changeBatch">
        <option value="">自动匹配完整范围</option>
        <option v-if="form.snapshotId && !batch" :value="form.snapshotId">{{ form.snapshotId.slice(0,12) }}</option>
        <option v-for="entry in catalogue" :key="entry.snapshotId" :value="entry.snapshotId">{{ entry.start }} 至 {{ entry.end }} · {{ entry.snapshotId.slice(0,8) }}</option>
      </select></label>
      <button v-if="cursor" type="button" @click="loadCatalogue(true)">更多批次</button>
      <label>{{ form.view==='ranking'?'业务日':'起始日' }}<input v-model="form.start" type="date" required></label>
      <label v-if="form.view!=='ranking'">结束日<input v-model="form.end" type="date" required></label>
      <label>范围<select v-model="form.scope"><option value="track">历史跟踪池</option><option value="observe">观察池</option><option value="current">以该批当前池回溯</option></select></label>
      <label v-if="form.view==='ranking'">方向<select v-model="form.order"><option value="inflow">净申购</option><option value="outflow">净赎回</option></select></label>
      <label v-if="form.view==='period'">周期<select v-model="form.grain"><option value="week">周</option><option value="month">月</option><option value="year">年</option></select></label>
      <label v-if="form.view==='instrument'||form.view==='period'">基金代码<input v-model="form.code" list="history-codes" :required="form.view==='instrument'" :placeholder="form.view==='period'?'留空统计整个池':'输入代码'"><datalist id="history-codes"><option v-for="code in batch?.codes??catalogue[0]?.codes" :key="code" :value="code"/></datalist></label>
      <button type="submit">查询历史</button>
    </form>
    <p v-if="batch" class="meta">该批次可用范围 {{ batch.start }} 至 {{ batch.end }}</p>
    <p v-if="network.errors.catalogue" role="alert">{{ network.errors.catalogue }} <button @click="loadCatalogue()">重试目录</button></p>
    <p v-if="network.busy.analysis || network.busy.catalogue" role="status">正在读取冻结数据…</p>
    <p v-if="network.errors.analysis" role="alert">{{ network.errors.analysis }} <button @click="load(lastQuery)">重试查询</button></p>
    <template v-if="result">
      <div v-if="result.status==='no_data'" role="status">
        <p>所选日期没有单个批次完整覆盖，请重新选择批次或缩短区间。</p>
        <ul><li v-for="entry in catalogue" :key="entry.snapshotId">{{ entry.start }} 至 {{ entry.end }} · {{ entry.snapshotId.slice(0,8) }}</li></ul>
      </div>
      <section v-else aria-label="查询结果">
        <div class="section-head history-result">
          <div><h2>{{ views[result.view] }}</h2><p class="meta">{{ result.filters.start }} 至 {{ result.filters.end }} · {{ {track:'历史跟踪池',observe:'观察池',current:'以该批当前池回溯'}[result.filters.scope] }} · {{ result.sampleScope==='sample'?'试点样本':'全范围批次' }}</p></div>
          <div class="history-download"><button :disabled="!result.rows.length || network.busy.export" @click="download('csv')">下载 CSV</button><button :disabled="!result.rows.length || network.busy.export" @click="download('xlsx')">下载 Excel</button></div>
        </div>
        <p class="meta history-snapshot">批次 {{ result.snapshotId }} · 生成于 {{ shanghai(result.generatedAt) }}（上海）</p>
        <p v-if="network.errors.export" role="alert">{{ network.errors.export }}</p>
        <p v-if="exported || network.busy.export" role="status">{{ network.busy.export?'正在生成文件…':exported }}</p>
        <p v-if="result.view==='ranking'">净额覆盖 {{ result.rankingCoverage?.netEffective??0 }} / {{ result.rankingCoverage?.netExpected??'应测待核' }} · 真实零 {{ result.zeroCount }} · 缺失 {{ result.missingCount }} <span v-if="result.dayStatus==='unknown'">· 日历待核</span><span v-if="result.dayStatus==='closed'">· 休市</span></p>
        <p v-if="result.gaps?.length" class="meta">{{ result.gaps.join('、') }}</p>
        <p v-if="!result.rows.length" role="status">该筛选没有可显示的记录</p>
        <template v-else>
          <p v-if="result.view==='heatmap'" class="heat-legend"><span>正额（红）</span><span>负额（绿）</span><span>零（浅灰）</span><span>缺失（蓝灰）</span><span>待核（黄）</span><span>范围外（银灰）</span><span>免测（淡紫）</span></p>
          <HistoryChart v-if="result.rows.some(row=>row.status!=='closed')" :key="result.view" :result="result" @select="openCell"/>
          <div class="table-scroll" tabindex="0" aria-label="历史分析数据表">
            <table><caption>历史数据 · 共 {{ result.rows.length }} 行</caption>
              <thead><tr><th v-for="column in result.columns" :key="column" scope="col">{{ columns[column]??column }}</th></tr></thead>
              <tbody><tr v-for="(row,i) in rows" :key="page*50+i">
                <td v-for="column in result.columns" :key="column">
                  <a v-if="column==='code' && detail(row)" :href="detail(row)">{{ cell(column,row[column]) }}</a>
                  <span v-else :class="column==='netFlow'?(Number(row[column])>0?'positive':Number(row[column])<0?'negative':''):''">{{ cell(column,row[column]) }}</span>
                </td>
              </tr></tbody>
            </table>
          </div>
          <div v-if="pages>1" class="history-pagination"><button :disabled="page===0" @click="page--">上一页</button><span>第 {{ page+1 }} / {{ pages }} 页</span><button :disabled="page+1>=pages" @click="page++">下一页</button></div>
        </template>
      </section>
    </template>
    <p v-else-if="ready && !catalogue.length && !network.errors.analysis && !network.errors.catalogue">暂无历史批次</p>
  </main>
</div>
</template>

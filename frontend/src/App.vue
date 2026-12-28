<script setup lang="ts">
import { ref, computed, onMounted, onBeforeUnmount } from 'vue'
import { amount, groups, type Summary, type Row, type Page } from './model'
import Chart from './Chart.vue'

const summary=ref<Summary|null>(null), rows=ref<Row[]>([])
const error=ref(''), detailError=ref(''), loading=ref(false)
const key=ref<'netFlow'|'turnover'>('netFlow')
let generation=0, controller:AbortController
/** 获取一份响应并验证 HTTP 成功，超时和取消由当前刷新轮次统一管理。 */
async function get<T>(path:string,signal:AbortSignal):Promise<T> {
  const response=await fetch('/api/v2/'+path,{signal})
  if(!response.ok) throw Error('数据读取失败，请重试')
  return response.json()
}
/** 绑定原快照读取最多五页。验证页条件、游标与代码唯一性，全部取齐才发布分组。 */
async function details(current:Summary,signal:AbortSignal,round:number) {
  let cursor:string|null=null
  const collected:Row[]=[], codes=new Set<string>(), cursors=new Set<string>()
  try {
    for(let page=0;page<5;page++) {
      const params=new URLSearchParams({date:current.date!,snapshotId:current.snapshotId!,scope:current.scope,method:current.method,limit:'100'})
      if(cursor) params.set('cursor',cursor)
      const data=await get<Page>('instruments?'+params,signal)
      if(round!==generation) return
      if(data.snapshotId!==current.snapshotId || data.date!==current.date || data.scope!==current.scope || data.method!==current.method) throw Error('批次不一致，请刷新')
      for(const row of data.items) {
        if(codes.has(row.code)) throw Error('明细代码重复，分组无法核对')
        codes.add(row.code); collected.push(row)
      }
      cursor=data.nextCursor
      if(!cursor) {
        groups(collected,'netFlow',current.netFlow!)
        groups(collected,'turnover',current.turnover!)
        rows.value=collected
        return
      }
      if(cursors.has(cursor)) throw Error('分页重复，分组无法核对')
      cursors.add(cursor)
    }
    throw Error('分组未取全，请缩小样本范围')
  } catch(e) {
    if(round===generation && !signal.aborted) detailError.value=(e as Error).message
  }
}
/** 开始独立刷新轮次。旧网络响应不能覆盖新汇总，加载新批次时先清除原明细。 */
async function refresh() {
  controller?.abort(); controller=new AbortController()
  const round=++generation, active=controller, signal=active.signal
  summary.value=null; rows.value=[]; error.value=''; detailError.value=''; loading.value=true
  const timer=setTimeout(()=>active.abort(),15000)
  try {
    const data=await get<Summary>('summary?scope=track',signal)
    if(round!==generation) return
    summary.value=data
    if(data.snapshotId && data.status!=='closed') await details(data,signal,round)
    if(round===generation && signal.aborted) detailError.value="明细读取超时，请重试"
  } catch(e) {
    if(round===generation) error.value=signal.aborted?'读取超时，请重试':(e as Error).message
  } finally {
    clearTimeout(timer)
    if(round===generation) loading.value=false
  }
}
/** 单模块重试沿用原编号，十五秒后终止，保留已成功的汇总。 */
async function retry() {
  if(!summary.value) return
  const round=++generation
  controller?.abort(); controller=new AbortController()
  const active=controller
  detailError.value=''
  const timer=setTimeout(()=>active.abort(),15000)
  await details(summary.value,active.signal,round)
  clearTimeout(timer)
  if(active.signal.aborted && round===generation) detailError.value='明细读取超时，请重试'
}
const grouped=computed(()=>summary.value?.[key.value] && rows.value.length?groups(rows.value,key.value,summary.value[key.value]!):[])
/** 翻译指标状态，保留未知与部分覆盖的差别供读者判断金额范围。 */
function status(value:string) {
  return ({complete:'完整',partial:'已知合计',unknown:'应测待核',missing:'金额缺失',not_applicable:'不适用'} as Record<string,string>)[value]??value
}
/** 转成上海时区显示批次生成时间，业务日仍按服务端原值展示。 */
function timestamp(value:string|null) {
  return value?new Date(value).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'}):'—'
}
onMounted(refresh)
onBeforeUnmount(()=>{ /* 页面离开后取消请求，阻止已销毁组件接收响应。 */ generation++; controller?.abort() })
</script>

<template>
  <div class="shell">
    <header><a class="brand" href="/preview/home">ETF 观察<span>每日看板</span></a><nav><a href="/preview/status">数据状态</a> <a href="/legacy">旧版看板</a></nav></header>
    <main>
      <div class="heading"><div><p>跟踪池日终数据</p><h1>{{ summary?.date ?? '每日资金观察' }}</h1></div><button @click="refresh">刷新数据</button></div>
      <p class="meta" v-if="summary">批次生成 {{ timestamp(summary.generatedAt) }}（上海）<span v-if="summary.sampleScope==='sample'"> · 试点样本</span></p>
      <p role="alert" v-if="error">{{ error }}</p>
      <p role="status" v-if="loading">正在核对当日数据…</p>
      <p v-if="summary?.status==='no_data'">暂无适用批次</p>
      <p v-if="summary?.status==='closed'">当日休市，金额不适用</p>
      <p v-if="summary?.status==='unknown'">当日日历待核</p>
      <section class="metrics" v-if="summary?.netFlow">
        <article v-for="item in (['netFlow','turnover'] as const)" :key="item">
          <h2>{{ item==='netFlow'?'净申赎估算':'成交额' }}</h2>
          <div class="number" :class="{positive:Number(summary[item]?.amount)>0,negative:Number(summary[item]?.amount)<0}" :title="(summary[item]?.amount??'缺失')+' 元'">{{ amount(summary[item]?.amount) }}<small>亿元</small></div>
          <p>{{ status(summary[item]!.status) }} <span class="coverage">{{ summary[item]?.effectiveCount }} / {{ summary[item]?.expectedCount??'应测待核' }} 只</span></p>
        </article>
      </section>
      <section class="contributions" v-if="summary?.snapshotId && summary.status!=='closed'">
        <div class="section-head"><h2>指数贡献</h2><label>指标 <select v-model="key"><option value="netFlow">净申赎估算</option><option value="turnover">成交额</option></select></label></div>
        <p role="alert" v-if="detailError">{{ detailError }} <button @click="retry">重试明细</button></p>
        <div class="columns" v-else-if="grouped.length"><Chart :groups="grouped"/><table><caption>按元核对后的已知贡献</caption><thead><tr><th>跟踪指数</th><th>亿元</th><th>有效只数</th></tr></thead><tbody><tr v-for="g in grouped" :key="g.name"><th>{{ g.name }}</th><td :title="g.amount?.toString()+' 元'">{{ amount(g.amount?.toString()) }}</td><td>{{ g.count }}</td></tr></tbody></table></div>
      </section>
      <section v-if="summary?.snapshotId && rows.length"><h2>基金详情</h2><div class="code-links"><a v-for="row in rows" :key="row.code" :href="'/preview/instruments/'+row.code+'?snapshotId='+summary.snapshotId+'&date='+summary.date+'&start='+summary.date+'&end='+summary.date+'&scope='+summary.scope+'&method='+summary.method">{{ row.code }}</a></div></section>
      <footer>金额为 ETF 整体净申赎估算。机构标签仅表示历史披露关系。</footer>
    </main>
  </div>
</template>

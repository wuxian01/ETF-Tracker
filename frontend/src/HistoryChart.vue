<script setup lang="ts">
import { ref, onMounted, onBeforeUnmount, watch } from 'vue'
import type { ECharts, EChartsOption } from 'echarts'
import type { HistoryResult, HistoryRow } from './history-model'
import { statuses } from './history-model'

const props=defineProps<{result:HistoryResult}>()
const emit=defineEmits<{select:[row:HistoryRow]}>()
const host=ref<HTMLDivElement>(), failure=ref(false)
let chart:ECharts|undefined, resize:ResizeObserver|undefined

/** 图形坐标以亿元呈现，表格和下载仍使用接口给出的精确元文本。 */
function coordinate(value:unknown) {
  return value==null?null:Number(value)/100000000
}

/** 根据有业务日键的输入绘图，休市只保留在表格。热力图色块有独立状态提示。 */
function options(result:HistoryResult):EChartsOption {
  const active=result.rows.filter(row=>row.status!=='closed')
  const dayKeys=[...new Set(active.map(row=>String(row.date)))]
  if(result.view==='heatmap') {
    const codes=[...new Set(active.map(row=>String(row.code)))].sort()
    const max=Math.max(1e-8,...active.map(row=>Math.abs(coordinate(row.netFlow)??0)))
    return {
      grid:{left:70,right:24,top:20,bottom:100},
      xAxis:{type:'category',data:dayKeys}, yAxis:{type:'category',data:codes},
      visualMap:{min:-max,max,dimension:2,orient:'horizontal',left:'center',bottom:4,
        inRange:{color:['#23674d','#eef2f4','#b53043']},text:['净申购','净赎回']},
      dataZoom:[{type:'slider',xAxisIndex:0,bottom:45}],
      tooltip:{renderMode:'richText',formatter:params=>{
        /* 值为零的待核色块只用于占位，提示使用真实元值及状态。 */
        const row=active[(params as {dataIndex:number}).dataIndex]
        return row?row.date+' / '+row.code+' · '+(row.netFlow??statuses[String(row.status)]??'缺失'):''
      }},
      series:[{type:'heatmap',data:active.map(row=>({
        value:[String(row.date),String(row.code),coordinate(row.netFlow)??0],
        itemStyle:row.netFlow==null?{color:({missing:'#c5d4df',unknown:'#f4d08b',outside_scope:'#edf2f7',
          not_applicable:'#e1dfea'} as Record<string,string>)[String(row.status)]??'#c5d4df'}:undefined,
      }))}],
    }
  }
  if(result.view==='ranking') return {
    grid:{left:75,right:40,bottom:32,top:30},
    yAxis:{type:'category',inverse:true,data:active.map(row=>String(row.code))},
    xAxis:{type:'value',name:'亿元'},
    tooltip:{trigger:'axis'},
    series:[{type:'bar',data:active.map(row=>({value:coordinate(row.netFlow),
      itemStyle:{color:Number(row.netFlow)<0?'#23674d':'#b53043'}}))}],
  }
  if(result.view==='period') return {
    grid:{left:72,right:40,top:48,bottom:75},
    legend:{data:['净申赎估算','成交额']}, tooltip:{trigger:'axis'},
    xAxis:{type:'category',data:active.map(row=>String(row.period))}, yAxis:{type:'value',name:'亿元'},
    dataZoom:[{type:'slider',xAxisIndex:0,bottom:6}],
    series:[{type:'bar',name:'净申赎估算',data:active.map(row=>({value:coordinate(row.netFlow),
      itemStyle:{color:Number(row.netFlow)<0?'#23674d':'#b53043'}}))},
    {type:'line',name:'成交额',connectNulls:false,data:active.map(row=>coordinate(row.turnover)),itemStyle:{color:'#376c91'}}],
  }

  // 指数变更时创建新线段，避免在不同指数点数之间画出虚假的变化。
  const segments:Array<{code:string; values:Array<number|null>}>=[]
  let current:typeof segments[number]|undefined
  for(let i=0;i<active.length;i++) {
    const row=active[i], code=String(row.indexCode??'')
    if(!code) { current=undefined; continue }
    if(current?.code!==code) {
      current={code,values:Array(active.length).fill(null)}
      segments.push(current)
    }
    current.values[i]=row.indexPoints==null?null:Number(row.indexPoints)
  }
  return {
    grid:{left:68,right:78,top:52,bottom:75}, tooltip:{trigger:'axis'},
    legend:{type:'scroll',data:['净申赎估算','成交额',...new Set(segments.map(s=>s.code))]},
    xAxis:{type:'category',data:dayKeys}, yAxis:[{type:'value',name:'亿元'},{type:'value',name:'指数点'}],
    dataZoom:[{type:'slider',xAxisIndex:0,bottom:6}],
    series:[{name:'净申赎估算',type:'bar',data:active.map(row=>({value:coordinate(row.netFlow),
      itemStyle:{color:Number(row.netFlow)<0?'#23674d':'#b53043'}}))},
    {name:'成交额',type:'line',connectNulls:false,data:active.map(row=>coordinate(row.turnover))},
    ...segments.map(segment=>({name:segment.code,type:'line' as const,yAxisIndex:1,
      connectNulls:false,data:segment.values,itemStyle:{color:'#9a762c'}}))],
  }
}

/** 延迟加载当前图表。模块或绘制失败后保留等价数据表。 */
async function render() {
  try {
    const ec=await import('./history-charts')
    if(!host.value) return
    if(!chart) {
      chart=ec.init(host.value)
      chart.on('click',event=>{
        /* 热力图点击携带服务端原始代码和业务日，表格也提供相同的键盘入口。 */
        const row=props.result.rows.filter(item=>item.status!=='closed')[event.dataIndex]
        if(props.result.view==='heatmap' && row) emit('select',row)
      })
    }
    chart.setOption(options(props.result),true)
  } catch {
    failure.value=true
  }
}
watch(()=>props.result,render)
onMounted(()=>{
  // 自适应容器内宽度，图表失败时其表格不受影响。
  render()
  resize=new ResizeObserver(()=>chart?.resize())
  if(host.value) resize.observe(host.value)
})
onBeforeUnmount(()=>{
  // 动态模块可能在离开后才完成，render 会在无宿主时停止。
  resize?.disconnect()
  chart?.dispose()
})
</script>
<template>
  <p v-if="failure" role="status">图表暂不可用，请查看下方数据表</p>
  <div v-else ref="host" class="chart history-chart" role="img" aria-label="历史分析图表，数据见相邻表格"></div>
</template>

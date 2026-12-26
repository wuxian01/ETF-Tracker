<script setup lang="ts">
import { ref, watch, onMounted, onBeforeUnmount } from 'vue'
import type { Group } from './model'
const props=defineProps<{groups:Group[]}>(), host=ref<HTMLDivElement>(), failed=ref(false)
let chart:import('echarts').ECharts|undefined, observer:ResizeObserver|undefined
/** 本地图表初始化失败时保留相邻表格。绘图才转换浮点，元级对账由模型完成。 */
async function render() {
  try {
    const echarts=await import('./charts')
    if(!host.value) return
    chart??=echarts.init(host.value)
    chart.setOption({animation:false,grid:{left:115,right:25,top:15,bottom:35},xAxis:{type:'value',name:'亿元'},yAxis:{type:'category',data:props.groups.map(g=>g.name)},series:[{type:'bar',data:props.groups.map(g=>({value:g.amount?.div(100000000).toNumber()??null,itemStyle:{color:g.amount?.isNegative()?'#16765c':'#ba343a'}}))}]},true)
  } catch { failed.value=true }
}
watch(()=>props.groups,render)
onMounted(()=>{ /* 容器变化时重算图形尺寸，手机布局不依赖固定宽度。 */ render(); observer=new ResizeObserver(()=>chart?.resize()); if(host.value) observer.observe(host.value) })
onBeforeUnmount(()=>{ /* 释放监听与画布，避免刷新和离开页面累积实例。 */ observer?.disconnect(); chart?.dispose() })
</script>
<template><div><p v-if="failed" role="status">图表暂不可用，请查看贡献表</p><div v-else ref="host" class="chart" role="img" aria-label="指数贡献图，具体数值见相邻表格"></div></div></template>

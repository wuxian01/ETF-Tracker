<script setup lang="ts">
import { ref, watch, onMounted, onBeforeUnmount } from 'vue'
import Decimal from 'decimal.js'
import type { Day } from './detail-model'
const props=defineProps<{items:Day[];date:string;mode:'flow'|'shares'}>()
const emit=defineEmits<{select:[date:string]}>()
const host=ref<HTMLDivElement>(), failed=ref(false)
let chart:import('echarts/core').ECharts|undefined, observer:ResizeObserver|undefined
/** 以同一业务日轴绘制两条曲线。绘图才转换浮点，缺值保留断点并使用表格作为等价信息。 */
async function render() {
  try {
    const ec=await import('./series-charts')
    if(!host.value) return
    if(!chart) {
      chart=ec.init(host.value)
      chart.on('click',event=>{ /* 点击图中业务日只改变选日，不把数组下标当日期。 */ if(typeof event.name==='string') emit('select',event.name) })
    }
    const days=props.items.filter(d=>d.status!=='closed')
    const fields=props.mode==='flow'?['netFlow','turnover'] as const:['shares','nav'] as const
    const names=props.mode==='flow'?['净申赎估算','成交额']:['份额','单位净值']
    chart.setOption({animation:false,tooltip:{trigger:'axis'},legend:{data:names},
      grid:{left:65,right:65,top:55,bottom:55},
      xAxis:{type:'category',data:days.map(d=>d.date)},
      yAxis:[{type:'value',name:props.mode==='flow'?'亿元':'亿份'},{type:'value',name:props.mode==='flow'?'亿元':'元/份'}],
      series:fields.map((field,i)=>({name:names[i],type:'line',yAxisIndex:i,connectNulls:false,
        data:days.map(d=>d.item?.[field]==null?null:new Decimal(d.item[field]!).div(field==='nav'?1:100000000).toNumber()),
        itemStyle:{color:i===0?'#245f80':'#91702b'}}))},true)
  } catch { failed.value=true }
}
watch(()=>[props.items,props.mode],render)
onMounted(()=>{ /* 保持响应式容器内尺寸，监听在卸载时回收。 */ render(); observer=new ResizeObserver(()=>chart?.resize()); if(host.value) observer.observe(host.value) })
onBeforeUnmount(()=>{ /* 异步加载完成时 host 已清除，render 不会再创建画布。 */ observer?.disconnect(); chart?.dispose() })
</script>
<template><p v-if="failed" role="status">图表暂不可用，请查看逐日明细</p><div v-else ref="host" class="chart" role="img" aria-label="业务日趋势图，完整数值见逐日明细"></div></template>

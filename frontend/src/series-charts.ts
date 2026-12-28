// 详情页只加载折线、图例、提示和坐标组件，避免把整个 ECharts 包放入首屏。
import { use, init } from 'echarts/core'
import { LineChart } from 'echarts/charts'
import { GridComponent, LegendComponent, TooltipComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
use([LineChart,GridComponent,LegendComponent,TooltipComponent,CanvasRenderer])
export { init }

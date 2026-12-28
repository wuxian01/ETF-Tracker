// 仅加载历史页所用图形、坐标及缩放组件，表格不依赖图形模块。
import { init, use } from 'echarts/core'
import { BarChart, HeatmapChart, LineChart } from 'echarts/charts'
import { GridComponent, DataZoomComponent, LegendComponent, TooltipComponent, VisualMapComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
use([BarChart,HeatmapChart,LineChart,GridComponent,DataZoomComponent,LegendComponent,TooltipComponent,VisualMapComponent,CanvasRenderer])
export { init }

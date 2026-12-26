// 仅打包首页使用的横条图、网格和 Canvas 渲染器，避免全量图表依赖进入产物。
import { use, init } from 'echarts/core'
import { BarChart } from 'echarts/charts'
import { GridComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
use([BarChart,GridComponent,CanvasRenderer])
export { init }


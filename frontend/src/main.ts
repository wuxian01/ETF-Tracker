import { createApp, defineAsyncComponent } from 'vue'
import App from './App.vue'
import Workspace from './Workspace.vue'
import './style.css'

// 旧书签使用片段导航，片段由浏览器转交旧入口以保留原有页面定位。
const legacy=new Set(['pool','etf','compare','status'])
if(legacy.has(location.hash.slice(1))) location.replace('/legacy'+location.hash)
else if(location.pathname==='/preview/holdings') {
  /** 仅在独立档案入口按需加载，旧页面无需获取持仓模块或请求档案。 */
  const loadHoldings = () => import('./Holdings.vue')
  createApp(defineAsyncComponent(loadHoldings)).mount('#app')
}
else if(location.pathname==='/preview/history') createApp(defineAsyncComponent(()=>import('./History.vue'))).mount('#app')
else createApp(location.pathname.includes('/preview/instruments/') || location.pathname.includes('/preview/status')?Workspace:App).mount('#app')

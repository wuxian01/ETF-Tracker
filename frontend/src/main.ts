import { createApp } from 'vue'
import App from './App.vue'
import './style.css'

// 旧书签使用片段导航，片段由浏览器转交旧入口以保留原有页面定位。
const legacy=new Set(['pool','etf','compare','status'])
if(legacy.has(location.hash.slice(1))) location.replace('/legacy'+location.hash)
else createApp(App).mount('#app')


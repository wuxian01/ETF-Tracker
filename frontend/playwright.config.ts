import { defineConfig } from '@playwright/test'
export default defineConfig({testDir:'./tests',use:{channel:process.platform==='darwin'?'chrome':undefined,baseURL:'http://127.0.0.1:5178'},webServer:{command:'npx vite --host 127.0.0.1 --port 5178',url:'http://127.0.0.1:5178',reuseExistingServer:true}})


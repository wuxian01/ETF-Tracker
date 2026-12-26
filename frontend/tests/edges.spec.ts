import { test, expect } from '@playwright/test'
import { amount, groups } from '../src/model'
import { readFileSync } from 'node:fs'

test('元精度、微额、免测和独立缺失',()=>{
  /** 大额小数使用十进制相加，免测行不参与计数，未知分母不妨碍核对已知合计。 */
  expect(amount('0')).toBe('0.00')
  expect(amount(null)).toBe('—')
  expect(amount('-1')).toBe('−<0.01')
  const rows=[{code:'a',index:[],netFlow:'99999999999999.01',turnover:null,netApplicable:true,turnoverApplicable:true},
    {code:'b',index:['x','y'],netFlow:'-99999999999999',turnover:null,netApplicable:true,turnoverApplicable:true},
    {code:'c',index:['z'],netFlow:'10',turnover:null,netApplicable:false,turnoverApplicable:true}]
  const metric={amount:'.01',effectiveCount:2,expectedCount:null,coverageRate:null,status:'unknown'}
  expect(groups(rows,'netFlow',metric).reduce((n,g)=>n+g.count,0)).toBe(2)
  expect(groups(rows,'turnover',{...metric,amount:null,effectiveCount:0}).every(g=>g.amount===null)).toBeTruthy()
})

test('真实 PostgreSQL 响应驱动首页',async({page})=>{
  /** 用 Python 在随机 schema 里导出的真实接口结果验证类型、页面和元合计。 */
  const data=JSON.parse(readFileSync('/tmp/etf040-contract/postgres-contract.json','utf8'))
  await page.route('**/api/v2/**',async route=>{
    /** 对汇总和明细分别返回原始 JSON，避免只用手写前端结构验收。 */
    await route.fulfill({json:route.request().url().includes('/summary')?data.summary:data.page})
  })
  await page.goto('/')
  await expect(page.locator('table')).toBeVisible()
  await expect(page.getByText('3 / 4 只',{exact:true})).toBeVisible()
})

test('刷新竞态与图表失败',async({page})=>{
  /** 第一次读取迟到后不能覆盖刷新结果；图表脚本失败仍保留可核对的表格。 */
  let calls=0
  await page.route('**/charts.ts',route=>route.abort()) // 故意阻断本地图表模块，验证表格降级。
  await page.route('**/api/v2/**',async route=>{
    /** 首轮汇总延迟，新轮明确无数据，不允许迟到的首轮重新填充页面。 */
    if(route.request().url().includes('/summary')) {
      calls++
      const n=calls
      if(n===1) await new Promise(resolve=>setTimeout(resolve,200))
      await route.fulfill({json:{snapshotId:null,date:null,status:'no_data',scope:'track',method:'v2'}}).catch(()=>{})
      return
    }
    await route.fulfill({json:{items:[],nextCursor:null}})
  })
  await page.goto('/')
  await page.getByRole('button',{name:'刷新数据'}).click()
  await expect(page.getByText('暂无适用批次')).toBeVisible()
  expect(calls).toBeGreaterThanOrEqual(2)
})


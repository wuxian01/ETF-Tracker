import { test, expect, type Page } from '@playwright/test'
import { readFileSync } from 'node:fs'
import { windowMetric } from '../src/detail-model'

/** 读取 Python 从隔离 PostgreSQL 真接口导出的夹具，字段和小数保持原始 JSON 表示。 */
function data() { return JSON.parse(readFileSync('/tmp/etf041-contract/data.json','utf8')) }

/** 在 Vite 下模拟生产预览入口文档；接口和模块仍使用同源路径，刷新与后退都可重放。 */
async function preview(page:Page) {
  const html=readFileSync('index.html','utf8').replace('src="/src/main.ts"','src="/static/home/src/main.ts"')
  await page.route(/\/preview\/(instruments\/[^/?]+|status)(\?.*)?$/,async route=>{
    // 只替换文档请求，生产入口另外由 Python 路由测试核对。
    if(route.request().resourceType()==='document') await route.fulfill({contentType:'text/html',body:html})
    else await route.continue()
  })
}

/** 固定代码、日期和编号的分享路径，防止测试通过缺省批次掩盖 URL 恢复问题。 */
function path(batch:ReturnType<typeof data>,status=false) {
  const id=batch.series.snapshotId
  return (status?'/preview/status':'/preview/instruments/510000')+'?snapshotId='+id+'&date=2026-01-06&start=2026-01-06&end=2026-01-07&scope=track&method=v2'
}

test('真实详情、手机桌面、日期联动及后退恢复',async({page})=>{
  /** 净额 30 元和折算基期应与真实单日接口相同；退出日不显示金额，图表使用断点。 */
  const batch=data(),calls:string[]=[]
  await preview(page)
  await page.route('**/api/v2/**',async route=>{
    // 记录首屏实际请求数，逐日图不允许按日请求服务端。
    calls.push(route.request().url())
    await route.fulfill({json:route.request().url().includes('/snapshots')?batch.catalogue:batch.series})
  })
  await page.goto(path(batch))
  await expect(page.locator('h1')).toHaveText('510000 详情')
  await expect(page.locator('.number').first()).toHaveAttribute('title','30 元')
  await expect(page.getByText('100',{exact:true})).toBeVisible()
  expect(calls.length).toBe(2)
  for(const width of [1440,375]) {
    await page.setViewportSize({width,height:1000})
    await expect.poll(()=>page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy()
    await page.screenshot({path:'test-results/detail-'+width+'.png',fullPage:false})
  }
  await page.getByRole('button',{name:'2026-01-07',exact:true}).click()
  await expect(page.locator('.number').first()).toHaveAttribute('title','缺失 元')
  await expect(page).toHaveURL(/date=2026-01-07/)
  expect(calls.length).toBe(2)
  await page.goBack()
  await expect(page.locator('.number').first()).toHaveAttribute('title','30 元')
  await page.reload()
  await expect(page.locator('.number').first()).toHaveAttribute('title','30 元')
})

test('历史覆盖和当前状态各自失败恢复',async({page})=>{
  /** 实时日志失败不隐藏历史覆盖；重试后窗口计数、上海时间与字段滞后按真接口显示。 */
  const batch=data(),calls:string[]=[]
  let failed=true
  await preview(page)
  await page.route('**/api/v2/**',async route=>{
    calls.push(route.request().url())
    const url=route.request().url()
    if(url.includes('/data-status') && failed) return route.fulfill({status:500})
    await route.fulfill({json:url.includes('/snapshots')?batch.catalogue:url.includes('/data-status')?batch.live:batch.summary})
  })
  await page.goto(path(batch,true))
  await expect(page.getByRole('heading',{name:'历史批次覆盖 · 2026-01-06'})).toBeVisible()
  await expect(page.getByRole('button',{name:'重试当前状态',exact:true})).toBeVisible()
  expect(calls.length).toBe(3)
  failed=false
  await page.getByRole('button',{name:'重试当前状态',exact:true}).click()
  await expect(page.getByText('最近任务 · 返回窗口 2 条')).toBeVisible()
  await expect(page.getByText('未结束',{exact:false}).first()).toBeVisible()
  for(const width of [1440,375]) {
    await page.setViewportSize({width,height:1000})
    await expect.poll(()=>page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy()
    await page.screenshot({path:'test-results/status-'+width+'.png',fullPage:false})
  }
})

test('图表错误与历史重试固定编号',async({page})=>{
  /** 第一次序列失败后重试原批次，图形模块失败仍能查看逐日值及来源定位。 */
  const batch=data()
  let failed=true
  await preview(page)
  await page.route('**/series-charts.ts',route=>route.abort()) // 故障只影响图形模块。
  await page.route('**/api/v2/**',async route=>{
    const url=route.request().url()
    if(url.includes('/snapshots')) return route.fulfill({json:batch.catalogue})
    expect(url).toContain('snapshotId='+batch.series.snapshotId)
    if(failed) return route.fulfill({status:500})
    await route.fulfill({json:batch.series})
  })
  await page.goto(path(batch))
  await expect(page.getByRole('button',{name:'重试历史',exact:true})).toBeVisible()
  failed=false
  await page.getByRole('button',{name:'重试历史',exact:true}).click()
  await expect(page.getByText('图表暂不可用，请查看逐日明细')).toBeVisible()
  await expect(page.getByRole('table').first()).toBeVisible()
  await expect(page.getByRole('heading',{name:'所选日来源定位'})).toBeVisible()
})

test('目录空、404、422 具有明确恢复入口',async({page})=>{
  /** 合法空目录停止历史读取，固定 ID 的错误资源不会被自动换成其他批次。 */
  const batch=data()
  let status=404,calls=0
  await preview(page)
  await page.route('**/api/v2/**',async route=>{
    calls++
    if(route.request().url().includes('/snapshots')) return route.fulfill({json:{items:[],nextCursor:null}})
    await route.fulfill({status,json:{detail:{parameter:'snapshotId'}}})
  })
  await page.goto('/preview/instruments/510000')
  await expect(page.getByText('暂无适用批次',{exact:true})).toBeVisible()
  expect(calls).toBe(1)
  await page.goto(path(batch))
  await expect(page.getByText('未知代码或批次',{exact:false})).toBeVisible()
  status=422
  await page.getByRole('button',{name:'重试历史',exact:true}).click()
  await expect(page.getByText('参数或范围无效 snapshotId',{exact:false})).toBeVisible()
})

test('窗口保留未知日而不跨缺口找够有效天数',()=>{
  /** 选中区间只有一个有效日及一个未知日，近五日不能报告完整窗口。 */
  const batch=data()
  const items=structuredClone(batch.series.items)
  items[1].status='unknown'; items[1].denominatorKnown=false
  const value=windowMetric(items,'2026-01-07',5)
  expect(value.amount).toBe('30')
  expect(value.effectiveCount).toBe(1)
  expect(value.expectedCount).toBeNull()
  expect(value.full).toBe(false)
})

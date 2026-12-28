import { test, expect } from '@playwright/test'
import { readFileSync } from 'node:fs'

test('切换代码取消旧轮次，重试保留原参数',async({page})=>{
  /** 第一轮序列延迟，在新代码读取成功后不允许旧代码覆盖；重试前未提交编辑不改变参数。 */
  const data=JSON.parse(readFileSync('/tmp/etf041-contract/data.json','utf8'))
  const html=readFileSync('index.html','utf8').replace('src="/src/main.ts"','src="/static/home/src/main.ts"')
  let fail=false
  await page.route(/\/preview\/instruments\/[^/?]+(\?.*)?$/,async route=>{
    // 分享路径的文档入口模拟生产静态入口，所有 JS/CSS 仍由 Vite 提供。
    if(route.request().resourceType()==='document') await route.fulfill({contentType:'text/html',body:html})
    else await route.continue()
  })
  await page.route('**/api/v2/**',async route=>{
    const url=route.request().url()
    if(url.includes('snapshots')) return route.fulfill({json:data.catalogue})
    const code=url.includes('510001')?'510001':'510000'
    if(code==='510000') await new Promise(resolve=>setTimeout(resolve,250))
    if(fail) return route.fulfill({status:500})
    const value=structuredClone(data.series)
    value.code=code
    if(code==='510001') value.items[0].item.netFlow='-30'
    await route.fulfill({json:value}).catch(()=>{}) // 被新轮次取消的旧请求可以正常结束。
  })
  const id=data.series.snapshotId
  await page.goto('/preview/instruments/510000?snapshotId='+id+'&date=2026-01-06&start=2026-01-06&end=2026-01-07&scope=track&method=v2')
  await page.getByLabel('基金代码',{exact:true}).fill('510001')
  await page.getByRole('button',{name:'查询历史',exact:true}).click()
  await expect(page.locator('.number').first()).toHaveAttribute('title','-30 元')
  await expect(page.locator('h1')).toHaveText('510001 详情')
  fail=true
  await page.getByRole('button',{name:'查询历史',exact:true}).click()
  await expect(page.getByRole('button',{name:'重试历史',exact:true})).toBeVisible()
  await page.getByLabel('基金代码',{exact:true}).fill('unsaved')
  fail=false
  await page.getByRole('button',{name:'重试历史',exact:true}).click()
  await expect(page.getByLabel('基金代码',{exact:true})).toHaveValue('510001')
  await expect(page.locator('.number').first()).toHaveAttribute('title','-30 元')
})

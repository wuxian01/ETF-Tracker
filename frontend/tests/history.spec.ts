import { expect, test, type Page } from '@playwright/test'
import { readFileSync } from 'node:fs'

/** 加载由隔离 PostgreSQL HTTP 回归写出的四视图与两种文件。 */
function fixture() {
  return JSON.parse(readFileSync('/tmp/etf050-contract/data.json','utf8'))
}

/** 模拟 FastAPI 预览文档路径；真实预览路由及 503 回退由 PostgreSQL 测试核对。 */
async function install(page:Page) {
  const html=readFileSync('index.html','utf8').replace('src="/src/main.ts"','src="/static/home/src/main.ts"')
  await page.route(/\/preview\/history(?:\?.*)?$/,async route=>{
    /* 只替换文档入口，静态 JS/CSS 仍由同源 Vite 提供。 */
    if(route.request().resourceType()==='document') await route.fulfill({contentType:'text/html',body:html})
    else await route.continue()
  })
}

/** 生成固定批次的分享 URL，字段来自真实 API 返回的规范筛选。 */
function share(result:ReturnType<typeof fixture>) {
  return '/preview/history?'+new URLSearchParams({...result.filters,snapshotId:result.snapshotId})
}

test('同一批次的四视图、日期和手机桌面',async({page})=>{
  /** 四个视图的真实原值应可在表格核验。每次直达只需目录与当前视图。 */
  const data=fixture(), calls:string[]=[]
  await install(page)
  await page.route('**/api/v2/**',async route=>{
    // 按实际请求记录下载以外的首屏调用，结果直接取真实隔离库响应。
    const url=new URL(route.request().url())
    calls.push(url.pathname)
    const body=url.pathname.endsWith('/snapshots')?data.catalogue:data[url.searchParams.get('view')!]
    await route.fulfill({json:body})
  })
  for(const view of ['ranking','instrument','period','heatmap']) {
    calls.length=0
    await page.goto(share(data[view]))
    await expect(page.getByRole('table')).toBeVisible()
    expect(calls).toEqual(['/api/v2/snapshots','/api/v2/history'])
    await expect(page.getByText(data[view].snapshotId,{exact:false}).last()).toBeVisible()
    if(view==='ranking') await expect(page.getByRole('table')).toContainText('-270')
    if(view==='instrument') {
      await expect(page.getByRole('table')).toContainText('12.34567890123456789')
      await expect(page.getByRole('table')).toContainText('1234.56')
    }
    if(view==='period') await expect(page.getByRole('table')).toContainText('2025-12-29')
    if(view==='heatmap') await expect(page.getByRole('table')).toContainText('范围外')
  }
  for(const width of [1440,375]) {
    await page.setViewportSize({width,height:920})
    await expect.poll(()=>page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy()
    await page.screenshot({path:'test-results/history-'+width+'.png'})
  }
  const code=page.getByRole('link',{name:'000001',exact:true}).first()
  await expect(code).toHaveAttribute('href',/snapshotId=.*2025-12-30|date=2025-12-30.*snapshotId=/)
  await code.focus()
  await expect(code).toBeFocused()
})

test('下载同一快照、图形降级和恢复',async({page})=>{
  /** 图表故障时 CSV 与 XLSX 仍可从已显示筛选下载，文件失败保留精确表格。 */
  const data=fixture()
  let failed=true
  await install(page)
  await page.route('**/history-charts.ts',route=>route.abort()) // 单独阻断图表依赖。
  await page.route('**/api/v2/**',async route=>{
    const url=new URL(route.request().url())
    if(url.pathname.endsWith('/snapshots')) return route.fulfill({json:data.catalogue})
    if(url.pathname.endsWith('/export')) {
      expect(url.searchParams.get('snapshotId')).toBe(data.heatmap.snapshotId)
      expect(url.searchParams.get('start')).toBe(data.heatmap.filters.start)
      if(failed) return route.fulfill({status:500})
      const format=url.searchParams.get('format')
      return route.fulfill({body:readFileSync('/tmp/etf050-contract/heatmap.'+format)})
    }
    await route.fulfill({json:data.heatmap})
  })
  await page.goto(share(data.heatmap))
  await expect(page.getByText('图表暂不可用，请查看下方数据表')).toBeVisible()
  await page.getByRole('button',{name:'下载 CSV'}).click()
  await expect(page.getByRole('alert')).toContainText('文件生成失败')
  await expect(page.getByRole('table')).toContainText('12.34567890123456789')
  failed=false
  for(const [button,fmt] of [['下载 CSV','csv'],['下载 Excel','xlsx']]) {
    const event=page.waitForEvent('download')
    await page.getByRole('button',{name:button}).click()
    const download=await event
    expect(download.suggestedFilename()).toBe('etf-heatmap-2025-12-30-2026-01-03.'+fmt)
    expect(readFileSync((await download.path())!)).toEqual(readFileSync('/tmp/etf050-contract/heatmap.'+fmt))
  }
})

test('切换、后退和无覆盖重试',async({page})=>{
  /** 慢排行请求不得覆盖周期视图；无覆盖提示列目录范围，重试保持当次条件。 */
  const data=fixture()
  await install(page)
  let empty=false
  await page.route('**/api/v2/**',async route=>{
    const url=new URL(route.request().url())
    if(url.pathname.endsWith('/snapshots')) return route.fulfill({json:data.catalogue})
    const view=url.searchParams.get('view')!
    if(view==='ranking') await new Promise(resolve=>setTimeout(resolve,220))
    if(empty) return route.fulfill({json:{...data[view],status:'no_data',snapshotId:null,filters:Object.fromEntries(url.searchParams)}})
    const filters={...data[view].filters,...Object.fromEntries(url.searchParams)}
    await route.fulfill({json:{...data[view],filters}}).catch(()=>{})
  })
  await page.goto(share(data.ranking))
  await page.getByRole('button',{name:'周期统计',exact:true}).click()
  await expect(page.getByRole('heading',{name:'周期统计',exact:true})).toBeVisible()
  await page.goBack()
  await expect(page.getByRole('heading',{name:'申赎排行',exact:true})).toBeVisible()
  await page.reload()
  await expect(page.getByRole('heading',{name:'申赎排行',exact:true})).toBeVisible()
  await expect(page).toHaveURL(new RegExp('snapshotId='+data.ranking.snapshotId))
  empty=true
  await page.getByLabel('冻结批次').selectOption('')
  await expect(page.getByText('所选日期没有单个批次完整覆盖',{exact:false})).toBeVisible()
})

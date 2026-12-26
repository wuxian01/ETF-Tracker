import { test, expect } from '@playwright/test'

/** 构造零净额、完整成交的真实接口形状，所有金额以元字符串提供。 */
function batch(n=4) {
  const metric={amount:'0',effectiveCount:n,expectedCount:n,coverageRate:1,status:'complete'}
  const summary={date:'2026-01-06',scope:'track',method:'v2',snapshotId:'frozen',generatedAt:'2026-01-06T16:00:00+08:00',status:'open',sampleScope:'full',netFlow:metric,turnover:{...metric,amount:String(n*300)}}
  const items=Array.from({length:n},(_,i)=>({code:String(510000+i),index:i===0?[]:i===1?['a','b']:['000300'],netFlow:'0',turnover:'300',netApplicable:true,turnoverApplicable:true}))
  return {summary,items}
}

test('桌面手机、两次请求和局部失败',async({page})=>{
  /** 模拟两批规模并验证汇总、分组表、布局及图表失败后的等价阅读。 */
  for(const n of [4,23]) {
    const data=batch(n), calls:string[]=[]
    await page.route('**/api/v2/**',async route=>{
      /** 记录核心请求，返回固定摘要，防止测试依赖正式数据库。 */
      calls.push(route.request().url())
      await route.fulfill({json:route.request().url().includes('/summary')?data.summary:{...data.summary,items:data.items,nextCursor:null}})
    })
    await page.goto('/')
    await expect(page.locator('table')).toBeVisible()
    expect(calls.length).toBe(2)
    await expect(page.getByText('多重映射待核',{exact:true})).toBeVisible()
    for(const width of [1440,375]) {
      await page.setViewportSize({width,height:900})
      expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy()
      await page.screenshot({path:'test-results/home-'+n+'-'+width+'.png',fullPage:true})
    }
    await page.unroute('**/api/v2/**')
  }
})

test('有界分页、重复代码和空批次',async({page})=>{
  /** 永远续页时停止在六次请求，空批次不启动明细，重复代码显示核对失败。 */
  let mode='budget',calls=0
  const data=batch()
  await page.route('**/api/v2/**',async route=>{
    /** 各页给不同代码及游标，触发请求上界而非重复游标保护。 */
    calls++
    const summary=mode==='empty'?{...data.summary,snapshotId:null,status:'no_data'}:data.summary
    await route.fulfill({json:route.request().url().includes('/summary')?summary:{...summary,items:mode==='duplicate'?[data.items[0],data.items[0]]:[{...data.items[0],code:String(calls)}],nextCursor:String(calls)}})
  })
  await page.goto('/')
  await expect(page.getByText('分组未取全，请缩小样本范围')).toBeVisible()
  expect(calls).toBe(6)
  mode='empty';calls=0
  await page.reload()
  await expect(page.getByText('暂无适用批次')).toBeVisible()
  expect(calls).toBe(1)
  mode='duplicate'
  await page.reload()
  await expect(page.getByText('明细代码重复，分组无法核对')).toBeVisible()
})

test('明细失败、重试、缺金额与批次不符',async({page})=>{
  /** 成功汇总在明细失败后保留，重试使用原编号，错误批次不得参与图表。 */
  const data=batch()
  let mode='fail'
  await page.route('**/api/v2/**',async route=>{
    /** 切换故障注入模式，保持当前摘要不变以检查局部恢复。 */
    if(route.request().url().includes('/summary')) return route.fulfill({json:data.summary})
    expect(route.request().url()).toContain('snapshotId=frozen')
    if(mode==='fail') return route.fulfill({status:500})
    await route.fulfill({json:{...data.summary,snapshotId:mode==='wrong'?'other':'frozen',items:data.items,nextCursor:null}})
  })
  await page.goto('/')
  await expect(page.getByRole('button',{name:'重试明细'})).toBeVisible()
  await expect(page.getByText('净申赎估算',{exact:true}).first()).toBeVisible()
  mode='wrong'
  await page.getByRole('button',{name:'重试明细'}).click()
  await expect(page.getByText('批次不一致，请刷新')).toBeVisible()
  mode='ok'
  await page.getByRole('button',{name:'重试明细'}).click()
  await expect(page.locator('table')).toBeVisible()
})


import { expect, test, type Page } from '@playwright/test'
import { readFileSync } from 'node:fs'

/** 从本机隔离库测试结果取公开响应，例如 one 保留前导零和六个自然半年期。 */
function sample(name:string) {
  return JSON.parse(readFileSync('/tmp/etf061-contract/' + name + '.json','utf8'))
}

/** 仅代理预览文档和档案 API。组件、样式和请求取消逻辑由真实浏览器执行。 */
async function install(page:Page) {
  const html = readFileSync('index.html','utf8').replace('src="/src/main.ts"','src="/static/home/src/main.ts"')
  await page.route(/\/preview\/holdings(?:\?.*)?$/, async route => {
    // Vite 的测试基址带有静态前缀，模拟 FastAPI 挂载的独立入口。
    await route.fulfill({contentType:'text/html', body:html})
  })
  let fails = 0
  await page.route('**/api/v2/holdings*', async route => {
    // 用超慢响应及一次 503 固定竞态窗口，重试应沿用完全相同的筛选。
    const p = new URL(route.request().url()).searchParams
    if (p.get('periodEnd') === '2021-12-31') await new Promise(resolve => setTimeout(resolve, 400))
    if (p.has('institution') && fails++ === 0) {
      return route.fulfill({status:503, json:{}})
    }
    const name = p.has('institution') ? 'single' : p.has('periodEnd') ? 'empty' : p.has('snapshotId') ?
      'fixed' : p.get('compare') === 'yearAgo' ? 'year' : p.has('code') ? 'one' : 'all'
    await route.fulfill({json:sample(name)})
  })
}

test('恢复指定批次、明确选期、快速切换和失败重试', async ({page}) => {
  // 从固定链接开始，跨期后不允许沿用之前的批次；后退时应恢复原链接。
  await install(page)
  const url = '/preview/holdings?asOf=2025-09-01&code=000001&snapshotId=' + sample('fixed').snapshot.id
  await page.goto(url)
  const submit = page.getByRole('button',{name:'查询档案'})
  const end = page.getByLabel('报告期末')
  await expect(page.getByLabel('ETF 代码')).toHaveValue('000001')
  await expect(page.getByText('参考批次 · 指定')).toBeVisible()
  await page.reload()
  await end.fill('2021-12-31')
  await submit.click()
  await expect(page.getByText(/所选两期暂无/)).toBeVisible()
  expect(page.url()).not.toContain('snapshotId')
  await page.goBack()
  await expect(end).toHaveValue('')
  expect(page.url()).toContain('snapshotId')
  await end.fill('2021-12-31')
  await submit.click()
  await end.fill('')
  await page.getByLabel('比较方式').selectOption('yearAgo')
  await submit.click()
  await page.waitForTimeout(500)
  await expect(page.getByRole('heading',{name:/2024-06-30/})).toBeVisible()
  await page.getByLabel('比较方式').selectOption('previous')
  await page.getByLabel('机构',{exact:true}).selectOption('huijin_inv')
  await submit.click()
  await expect(page.getByRole('alert')).toBeVisible()
  const failed = page.url()
  await page.getByRole('button',{name:'重试'}).click()
  await expect(page.getByText(/中央汇金投资有限责任公司/).first()).toBeVisible()
  expect(page.url()).toBe(failed)
})

for (const width of [375, 1440]) {
  test(width + ' 像素下对照表、原文和六期缺口', async ({page}) => {
    // 从 HTTP 导出值独立计算显示文本，验证每列顺序，避免两家机构或两期错位。
    await page.setViewportSize({width,height:950})
    await install(page)
    await page.goto('/preview/holdings?asOf=2025-09-01&code=000001')
    const data = sample('one')
    await expect(page.locator('.values')).toHaveCount(data.rows.length)
    for (const [index, row] of data.rows.entries()) {
      const line = page.locator('.values').nth(index)
      await expect(line.locator('th')).toContainText(row.name)
      const cells = line.locator('td')
      for (const [i, value] of [row.base.shares,row.current.shares,row.deltaShares,
                               row.base.fundShares,row.current.fundShares].entries()) {
        await expect(cells.nth(i)).toContainText(value.toLocaleString('en-US'))
      }
      await expect(page.locator('.warning').nth(index)).toContainText('份额口径可能变化')
      const points = page.locator('.series table').nth(index).locator('tbody tr')
      await expect(points).toHaveCount(6)
      for (const [i, point] of data.timeline[index].points.entries()) {
        const line = points.nth(i)
        await expect(line.locator('th')).toHaveText(point.periodEnd)
        await expect(line.locator('td').first()).toHaveText(point.evidence?.announced ?? '—')
        await expect(line.locator('td').last()).toHaveText(point.shares === null ?
          (point.state === 'absent' ? '原表未列名' : '缺少报告') : point.shares.toLocaleString('en-US'))
      }
    }
    // 不使用鼠标展开，验证公告级别、页码、精度、分母以及外链隔离。
    const first = page.locator('.trace summary').first()
    await first.focus()
    await page.keyboard.press('Enter')
    const cards = page.locator('.sources').first().locator('article')
    for (const [index, item] of [data.rows[0].base,data.rows[0].current].entries()) {
      const card = cards.nth(index)
      for (const word of [item.evidence.notice,item.evidence.digest,'仅日期','原版','官方来源',
                         '第 2–2 页',item.basis,item.percent+'%']) await expect(card).toContainText(word)
      await expect(card.locator('a')).toHaveAttribute('href',item.evidence.url)
      await expect(card.locator('a')).toHaveAttribute('rel','noopener noreferrer')
    }
    expect(await page.evaluate(() => {
      // 长摘要不得造成整个视口横向滚动。
      return document.documentElement.scrollWidth <= window.innerWidth
    })).toBe(true)
    await page.screenshot({path:'/tmp/etf061-contract/preview-'+width+'.png',fullPage:true})
    await page.goto('/preview/holdings?asOf=2025-09-01')
    await page.locator('.trace summary').last().click()
    const mirror = page.locator('.sources').last()
    await expect(mirror).toContainText('转载件')
    await expect(mirror.locator('a')).toHaveCount(0)
    await expect(page.locator('.values').last()).toContainText('不可比')
    await expect(page.locator('.values').last()).toContainText('缺少报告')
  })
}

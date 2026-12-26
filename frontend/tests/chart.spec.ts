import { test, expect } from '@playwright/test'
import { readFileSync } from 'node:fs'

test('图表故障、键盘与独立缺失',async({page})=>{
  /** 实际摘要只有成交额缺失时，净额仍显示已知合计，图表失败保留等价表格。 */
  const data=JSON.parse(readFileSync('/tmp/etf040-contract/postgres-contract.json','utf8'))
  data.summary.turnover={amount:null,effectiveCount:0,expectedCount:4,coverageRate:0,status:'missing'}
  for(const row of data.page.items) row.turnover=null
  await page.route('**/charts.ts',route=>route.abort()) // 阻断图形模块，不能阻断数字表格。
  await page.route('**/api/v2/**',async route=>{
    /** 复用真实接口结构，只移除成交额以模拟旧快照。 */
    await route.fulfill({json:route.request().url().includes('/summary')?data.summary:data.page})
  })
  await page.goto('/')
  await expect(page.locator('table')).toBeVisible()
  await expect(page.getByText('图表暂不可用，请查看贡献表')).toBeVisible()
  await expect(page.getByText('金额缺失',{exact:false})).toBeVisible()
  await page.getByRole('combobox').focus()
  await expect(page.getByRole('combobox')).toBeFocused()
  await page.keyboard.press('Tab')
  await page.getByRole('combobox').selectOption('turnover')
  await expect(page.getByRole('combobox')).toHaveValue('turnover')
  await expect(page.locator('tbody tr').first()).toContainText('—')
})


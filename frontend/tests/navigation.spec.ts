import { test, expect } from '@playwright/test'

test('旧片段书签转到旧入口',async({page})=>{
  /** 旧首页根路径片段由浏览器转向旧页，保留片段值，不触发虚构的单只定位。 */
  await page.route('**/api/v2/**',route=>route.fulfill({json:{status:'no_data',snapshotId:null}}))
  await page.route('**/legacy',route=>route.fulfill({body:'旧页面'}))
  await page.goto('/#etf')
  await expect(page).toHaveURL(/\/legacy#etf$/)
})


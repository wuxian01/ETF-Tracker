# v0.4.0 隔离实施验收

用户已批准前 11 项实施。OpenSpec 进度 11/13，4.1、4.2 等待 v0.2.4 真实批次及 v0.3.0 最终验收。此阶段保留活动变更。

| 任务 | 实现与验证 |
| --- | --- |
| 1.1 | frontend/package-lock.json 锁定依赖；npm ci --offline --ignore-scripts 后 npm run build 成功，含 vue-tsc 检查。 |
| 1.2 | Vite 输出 static/home，Docker 多阶段构建成功，容器内断言新旧 index.html 均存在，预览入口与静态资产路径保持同源。 |
| 1.3 | model.ts 描述金额和两项指标类型，tests/test_home.py 在随机 PostgreSQL schema 导出真实 API 响应，浏览器直接读取并渲染，覆盖 3/4 净额与 4/4 成交。 |
| 2.1 | App.vue 按刷新轮次、AbortController 和快照绑定请求，最多五页明细；迟到读取及重试批次校验由浏览器验证。 |
| 2.2 | 独立指标卡保留零、null、部分覆盖和未知分母，微额显示方向。model 测试检查零和负微额，chart 测试检查单项缺失。 |
| 2.3 | groups 使用 Decimal 求和；独立测试含大额小数相抵、免测、未知分母及全缺；无映射、多映射独立分组。 |
| 2.4 | 图表动态加载，故障时表格继续可读。浏览器模拟图表脚本失败并核对表格、指标切换及键盘焦点。 |
| 2.5 | 1440px 与 375px 下均无页面横向溢出，四份截图保存于 frontend/test-results。手机图表画布溢出已修正。 |
| 3.1 | 4/23 样本均两次核心请求，持续分页在六次停止；重复代码、无批次另行验证。 |
| 3.2 | 浏览器模拟 500、错误快照、无数据、迟到汇总、缺成交额与图表模块故障，保留可信汇总及可恢复状态。 |
| 3.3 | Python 隔离入口测试涵盖默认切换、缺产物回退、独立旧页与 v1；浏览器验证旧片段转发；构建和回归通过。 |

## 实际执行

- npm run build 成功，主模块约 108 KB，图表按需约 464 KB（压缩前）。
- Docker 镜像 etf-tracker:v040-isolated 构建成功，并通过容器内静态文件检查。
- npm test 使用本机 Google Chrome，8 项通过。当前 macOS 无法安装对应 Playwright Chromium，采用已安装的 Chrome；Linux 配置使用 Chromium。
- 隔离 TEST_DATABASE_URL、随机 schema 的 pytest tests/ -q --tb=short --maxfail=1 为 91 项通过，1 条 Starlette 测试客户端弃用提示。
- 单独再次运行 tests/test_home.py 导出真实浏览器夹具，2 项通过。

## 注释复核

model.ts 的金额展示说明微额、零和缺失，groups 说明元级对账及免测边界。App.vue 的请求函数分别说明 HTTP 异常、快照绑定、页数上限、刷新序号与重试，关键分段标出发布数据前的校验。Chart.vue 说明浮点转换仅用于绘图及实例释放。main.py 的首页选择函数说明配置作用、缺产物诊断与回退，新增两个路由含中文说明。Python 测试和浏览器场景说明触发输入、期望与回归目的。

## 后续验收边界

浏览器覆盖模拟数据和隔离库真实接口结构；生产历史批次金额、分组与默认入口发布继续等待指定前置条件。预览为 /preview/home，旧页为 /legacy。ETF_HOME_PREVIEW_DEFAULT 仅用于隔离切换演练。重建或回退不修改数据库，既有 v1 及旧静态文件继续可读。

# 新版页面本地验证

在 frontend 目录执行 npm ci、npm run build，构建产物写入 static/home。运行原有 Web 服务后，/preview/home 提供新版预览，/legacy 提供旧版页面。

浏览器测试使用 npm test。首次在 Linux 安装测试浏览器可执行 npx playwright install chromium；macOS 使用已安装的 Google Chrome。先运行 tests/test_home.py 和 tests/test_detail_status.py，分别在独立 PostgreSQL 测试库生成 /tmp/etf040-contract/postgres-contract.json 与 /tmp/etf041-contract/data.json，供浏览器逐字段验证。

ETF_HOME_PREVIEW_DEFAULT=1 用于隔离环境演练根入口切换。默认仍使用旧首页。产物缺失时根入口回到旧首页，预览入口返回 503。真实批次与 v0.3.0 最终验收通过后再评估正式默认入口切换。

Docker 构建先在 Node 阶段执行锁文件安装及类型检查，再将静态产物复制至 Python 运行镜像。运行容器不需要 Node。

详情预览位于 /preview/instruments/{code}，数据状态预览位于 /preview/status。查询串支持 snapshotId、date、start、end、scope、method。历史选择与当前任务窗口分别标明时间，重试历史使用原有固定参数。

<h1 align="center"><img src="docs/cover.svg" width="100%" alt="ETF-Tracker · 沪深 ETF 成交与申赎观察"></h1>

<p align="center">
  跟踪中央汇金在基金年报中披露持有的 <b>23 只 ETF</b>，覆盖 <b>11 类指数</b>。
</p>

<p align="center">
  <a href="#看板预览">看板预览</a>　·　<a href="#快速开始"><b>快速开始</b></a>　·　<a href="#数据口径">数据口径</a>　·　<a href="docs/deployment.md">阿里云部署 ↗</a>
</p>

## 看板预览

先看哪些指数的成交额放大，再打开单只 ETF，比较份额变化与净申赎。点击截图可查看原图。

| [![持仓池综合成交](docs/screenshots/pool.png)](docs/screenshots/pool.png) | [![单只 ETF 份额和申赎](docs/screenshots/etf.png)](docs/screenshots/etf.png) | [![采集任务状态](docs/screenshots/status.png)](docs/screenshots/status.png) |
| :---: | :---: | :---: |
| **市场成交**<br>成交额与前五日均值 | **基金申赎**<br>份额、净值与净申赎 | **数据状态**<br>更新日期与失败记录 |

> [!NOTE]
> **成交放大，基金份额也可能不变。** 投资者之间买卖已有份额会产生成交额，但不会增加基金总份额。看板统计整只基金的变化，无法识别中央汇金的每日交易。

## 快速开始

**v0.2.1 · PostgreSQL 17**　使用 Docker Desktop 或 Linux Docker Engine 与 Compose v2。在当前版本的仓库根目录运行以下命令。首次构建和日历采集需要联网。

```bash
# 首次生成开发密码，保留已存在的配置
test -f .env || (umask 077 && printf 'POSTGRES_PASSWORD=%s\n' "$(openssl rand -hex 24)" > .env)
docker compose build web
docker compose up -d --no-build web
docker compose run --rm collector init
```

打开 [本地看板](http://127.0.0.1:18020/)。启动时先等待数据库就绪并运行 Alembic，再提供 Web 服务。`init` 只初始化跟踪池和交易日历。按需运行 `docker compose run --rm collector catchup 10` 拉取近期行情、份额及净值，然后在「数据状态」核对采集结果。

> [!IMPORTANT]
> 本版使用独立的 PostgreSQL 数据卷。旧 SQLite 文件不会自动导入或修改。原有用户请保留旧库与备份，按 [历史迁移与恢复演练](docs/history-migration.md) 在独立库中验证。

<details>
<summary><strong>日常命令</strong> · 盘后更新、历史补采、交易日历与分时行情</summary>


在项目目录执行以下命令。请等当前采集结束后再开始下一项。

| 用途 | 命令 |
| --- | --- |
| 盘后更新日线、份额、净值和净申赎 | `docker compose run --rm collector update` |
| 回补最近 30 个交易日的份额及相关数据 | `docker compose run --rm collector catchup 30` |
| 刷新交易日历 | `docker compose run --rm collector calendar` |
| 单独获取分钟线或行情快照 | `docker compose run --rm collector minute` 或 `docker compose run --rm collector quotes` |
| 查看所有命令 | `docker compose run --rm collector --help` |

</details>

**需要长期运行？** [阿里云 ECS 单机部署指南](docs/deployment.md) 包含持久化存储、后台服务、定时采集、访问控制和备份恢复。

## 数据口径

观察池依据 2025 年基金年报前十大持有人信息整理。汇金投资涉及 21 只，汇金资管涉及 15 只，两者有重叠。[当前配置](app/config.py) 去重后共 23 只。页面提供持有人标签，尚未提供逐期机构持仓数量。

**净申赎估算金额 =（当日总份额 − 上一可比交易日总份额）× 当日单位净值**

例如，份额从 10 亿份增至 10.2 亿份，单位净值为 4 元，估算净申购为 **0.8 亿元**。二级市场成交额另行统计。缺少基期、同日净值或中间交易日份额时，应留空。

| 数据 | 来源 | 单位 |
| --- | --- | --- |
| 日线行情 | 新浪财经，失败时尝试东方财富 | 价格为元，成交量为手，成交额为元 |
| 基金份额 | 上交所、深交所日频数据 | 份 |
| 单位净值 | 东方财富 | 元 / 份 |
| 分钟线与快照 | 东方财富，单独采集 | 页面成交额按亿元展示 |
| 交易日历 | 新浪财经，失败时按工作日近似 | 日期 |

### 历史数据的局限

- 最新行情日只能说明行情进度。份额和净值可能稍后披露，请分别核对日期和有效天数。
- 历史接口回溯范围可能变化。当前补采的净值按自然日回看，长区间可再依次运行 `navs`、`flow` 补充净值并重算。
- 同日多来源份额可能重复显示。历史成交与申赎覆盖区间不同，对照图可能错位。遇到份额折算或异常波动时请核对基金公告。
- 分钟线受上游限流影响，历史分时切换尚不完整。

## 运行架构

**采集和查询独立运行。** 采集进程通过 AKShare 获取行情、份额与净值，校验后写入PostgreSQL 17。FastAPI 从同一数据库读取历史记录，再由浏览器用 ECharts 绘图。上游行情源暂时不可用时，仍可查询已保存的数据。

[采集适配器](app/adapters/) · [净申赎计算](app/flows.py) · [查询接口](app/api/) · [核心测试](tests/test_core.py)

按[隔离库测试说明](docs/deployment.md#本地开发与测试)运行测试，检查重复写入、交易日缺口、单位换算和窗口汇总。

---

<p align="center"><a href="LICENSE">Apache 2.0</a>　·　<a href="docs/deployment.md">部署与备份</a>　·　<a href="#看板预览">返回看板 ↑</a></p>

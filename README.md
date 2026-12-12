<div align="center">

# ETF-Tracker

**国家队持仓 ETF 看板 · 个人数据工具**

[![Python](https://img.shields.io/badge/Python-3.13-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.11x-009485?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![SQLite](https://img.shields.io/badge/SQLite-WAL-003B57?logo=sqlite&logoColor=white)](https://www.sqlite.org/)
[![License](https://img.shields.io/badge/License-Apache%202.0-blue.svg)](LICENSE)
[![Tests](https://img.shields.io/badge/tests-7%20passed-brightgreen)](tests/test_core.py)

> 免费数据源采集 → SQLite 逐日留存 → FastAPI 查询 → 静态页面展示
> 模块化单体，不引入微服务与前端构建系统

[看板预览](#界面预览) · [快速开始](#快速开始) · [部署到服务器](#部署到服务器) · [数据口径](#数据口径) · [架构](#架构) · [已知限制](#已知限制)

</div>

---

## 它能做什么

跟踪中央汇金两家主体在基金定期报告中披露的持仓 ETF，回答三个问题：

| 问题 | 看板页面 | 关键图表 |
|---|---|---|
| 国家队持仓 ETF 整体成交是否放大？ | 持仓池综合成交 | 日度量额双轴、分时累计、按指数拆分 |
| 单只 ETF 的份额如何变化？ | ETF 份额与申赎 | 份额＋净值双轴（留存期前留空） |
| 申赎是否真金白银在流入？ | ETF 份额与申赎 | 净申赎估算柱、申赎与成交对照、多窗口汇总 |
| 数据到底可不可信？ | 数据状态 | 每个采集任务的目标日、状态、覆盖与失败原因 |

<details>
<summary><b>当前数据快照</b>（2026-12-11 真实数据，非模拟）</summary>

| 指标 | 数值 |
|---|---|
| 持仓池 | 23 只 ETF，11 类跟踪指数 |
| 日线覆盖 | 25 个交易日 |
| 当日成交额合计 | 506.9 亿元 |
| 当日成交量合计 | 21,310 万手 |
| 510300 最新份额 | 597.76 亿份 |
| 510300 今日净申赎 | +13.35 亿元（净申购） |
| 510300 近 20 日净申购 | +571.43 亿元 |

**手算校验**：510300 在 12-11 份额由 594.47 增至 597.76 亿份，增量 3.29 亿份 × 当日净值 4.064 ≈ +13.35 亿元，与页面一致。

</details>

---

## 界面预览

### 持仓池综合成交

![持仓池综合成交](docs/screenshots/pool.png)

### ETF 份额与申赎

![ETF 份额与申赎](docs/screenshots/etf.png)

### 数据状态

![数据状态](docs/screenshots/status.png)

---

## 快速开始

```bash
# 1. 环境
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# 2. 初始化：建表、写入 23 只持仓池、刷新交易日历
.venv/bin/python -m app init

# 3. 采集（按需执行，顺序即依赖顺序）
.venv/bin/python -m app daily                # 日线行情：新浪主源，东财降级
.venv/bin/python -m app backfill-shares 120  # 沪市份额历史回补（可回溯）
.venv/bin/python -m app shares               # 当日份额：沪市 + 深市
.venv/bin/python -m app navs                 # 单位净值
.venv/bin/python -m app flow                 # 净申赎重算（依赖份额＋净值）
.venv/bin/python -m app minute               # 分钟线：仅东财，限流时需重试

# 4. 启动看板
.venv/bin/python -m app serve --port 8000
```

打开 <http://127.0.0.1:8000/>。测试：`.venv/bin/python -m pytest tests/ -q`（7 项）。

> 完整 CLI：`.venv/bin/python -m app --help`

---

## 部署到服务器

默认 `serve` 只绑定 `127.0.0.1`，仅供本机调试。部署到服务器时用环境变量覆盖：

```bash
ETF_HOST=0.0.0.0 PORT=8000 .venv/bin/python -m app serve
```

### 1. 服务器准备

```bash
sudo apt update && sudo apt install -y python3-venv python3-pip git nginx
git clone <你的仓库地址> /opt/ETF-Tracker
cd /opt/ETF-Tracker
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

### 2. 初始化数据

`data/etf.db` 与 `data/raw/` 被 `.gitignore` 排除，**不会随代码克隆**，需要在服务器上生成一次：

```bash
.venv/bin/python -m app init
.venv/bin/python -m app daily
.venv/bin/python -m app backfill-shares 120
.venv/bin/python -m app shares
.venv/bin/python -m app navs
.venv/bin/python -m app flow
```

### 3. 常驻服务（systemd）

`/etc/systemd/system/etf-tracker.service`：

```ini
[Unit]
Description=ETF-Tracker dashboard
After=network-online.target

[Service]
Type=simple
User=www-data
WorkingDirectory=/opt/ETF-Tracker
Environment=ETF_HOST=127.0.0.1
Environment=PORT=8000
ExecStart=/opt/ETF-Tracker/.venv/bin/python -m app serve
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now etf-tracker
sudo systemctl status etf-tracker
```

这里让后端只监听 `127.0.0.1`，由 Nginx 对外提供 80/443，避免把 8000 端口直接暴露。

### 4. Nginx 反代与访问控制

`/etc/nginx/sites-available/etf-tracker`：

```nginx
server {
    listen 80;
    server_name your-domain-or-ip;

    location / {
        auth_basic "ETF Tracker";
        auth_basic_user_file /etc/nginx/.htpasswd;
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
    }
}
```

```bash
sudo htpasswd -c /etc/nginx/.htpasswd yourname
sudo ln -s /etc/nginx/sites-available/etf-tracker /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
```

看板没有内置登录，务必用 Basic Auth 或 IP 白名单限制访问。公网 HTTPS 可用 `certbot --nginx` 免费签发证书。

### 5. 每日自动更新

一个命令完成盘后全部采集：`update` 会先检查交易日，再依次执行日线 → 份额 → 净值 → 净申赎重算，带文件锁防止重入，每步写入 `ingest_run` 供状态页追溯。

```bash
.venv/bin/python -m app update          # 交易日执行；非交易日自动跳过
.venv/bin/python -m app catchup 30      # 回补最近 30 个交易日的缺口（幂等，可反复跑）
.venv/bin/python -m app update --force  # 强制在任意日期执行
```

**Linux 服务器（cron）** — 时区设为 `Asia/Shanghai`：

```cron
0 21 * * 1-5 cd /opt/ETF-Tracker && .venv/bin/python -m app update >> data/ingest.log 2>&1
```

**本地 Mac（launchd）** — 仓库自带 `docs/com.etftracker.daily.plist`，21:00 触发，比 cron 好在睡眠唤醒后会补跑错过的任务：

```bash
cp docs/com.etftracker.daily.plist ~/Library/LaunchAgents/
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.etftracker.daily.plist
launchctl list | grep etftracker     # 确认已加载
```

数据新鲜度会显示在「数据状态」页顶部：最新数据日落后于应有交易日时，会提示滞后天数。若长期无人值守，建议每周手动跑一次 `catchup 30` 兜底。

若服务器在家里而非公网 VPS，还需在路由器做端口转发，或用 Tailscale/ZeroTier 等组网后访问内网地址。完成后在本地浏览器打开 `http://your-domain-or-ip/`。

### 开发环境代理

本地开 VPN 时（本机 mixed 端口 `127.0.0.1:7897`，HTTP/SOCKS5 均可），git 已配置全局代理，push/clone 不依赖 shell 环境变量：

```bash
git config --global http.proxy http://127.0.0.1:7897
git config --global https.proxy http://127.0.0.1:7897
```

其他需要翻墙的命令（curl / pip / npm 等）可加载仓库内的切换脚本：

```bash
source docs/proxy.sh
proxy-on          # 开启：设置 http(s)_proxy / all_proxy，保留 no_proxy 本地地址
proxy-status      # 查看当前代理配置与 GitHub 连通性
proxy-off         # 关闭
```

> 排错提示：若 git 报 502 或 `CONNECT tunnel failed`，先 `proxy-status` 看环境变量是否指向了失效端口。git 自身配置的优先级高于环境变量，两者并存时以 git 配置为准。

---

## 数据口径

### 数据源

按指标选源，不绑定一家。下表为 2026-12-12 实测结论：

| 指标 | 来源 | 入库单位 | 覆盖范围与注意点 |
|---|---|---|---|
| 日线行情 | `fund_etf_hist_sina`（新浪） | 量=手，额=元 | 历史充足，沪深均可用；东财 push2 常限流，作降级 |
| 分钟线 | `fund_etf_hist_min_em`（东财） | 量=手，额=元 | 唯一来源，仅近 5 个交易日、不复权 |
| 盘中快照 | `fund_etf_spot_em`（东财） | 同上 | 限流时降级为最后一根日线 |
| 份额・沪市 | `fund_etf_scale_sse(date)` | 份 | 可回溯至少 6 个月 |
| 份额・深市 | `fund_scale_daily_szse(start,end)` | 份 | **深交所日频，可回溯约 6 个月**；与快照接口 `fund_etf_scale_szse()` 口径一致（实测 781 只完全相同） |
| 单位净值 | `fund_exchange_nav_hist_em` | 元/份 | 支持日期区间，首建库全量较慢，日更只拉近 7 天 |
| 交易日历 | `calendar_trade_date_hist_sina` | — | 接口已更名，覆盖至年末 |

> 深市份额曾误用无日期参数的快照接口，导致 2026-12-09～12-11 三天缺口；改用日频接口后已完整补回。沪深份额均支持按目标日回溯，某天采集失败可在次日用 `catchup` 补，不依赖当日留存。

> 新浪日线 `volume` 单位为**份**，采集时除以 100 归一为手。校验模块用 `成交额 / (成交量 × 100) ≈ 收盘价` 反向检查，曾据此拦下单位错误数据。

### 净申赎估算

```
flow(T) = (shares(T) − shares(T−1)) × nav(T)
```

- **T−1 必须是相邻可比交易日**：若两份额日之间存在交易日（缺日），留空，不补零。
- **首日无基期**：留空，不产生虚假流量。
- **深市**：份额可回溯约 6 个月，超出窗口的早期日期留空。
- 这是**估算值**，不等同真实资金流，更不能据此判断交易主体。

### 持仓池口径

中央汇金投资（21 只）＋ 中央汇金资管（15 只），合并去重 **23 只**、11 类跟踪指数。来源为 2025 年基金年报「前十大持有人」披露——这是**披露下限**，且滞后于报告期。

---

## 架构

```mermaid
flowchart LR
    A["免费数据源<br/>新浪 / 沪深交易所 / 东财"] --> B["适配器<br/>统一字段与单位"]
    B --> C["质量校验<br/>日期・列・单位・缺失・突变"]
    C --> D[("SQLite WAL<br/>12 张表")]
    D --> E["FastAPI<br/>/api/v1/*"]
    E --> F["静态页面<br/>DAO 预取 + ECharts"]

    G["原始响应落盘"] -.-> C
    H["ingest_run<br/>采集审计"] -.-> D
```

**为什么不用微服务**：个人看板单机单用户，模块边界已由目录划分；采集与查询是两个进程、同一代码库。出现持续写争用或多机需求时再迁 PostgreSQL，届时改动集中在 `store.py` 与 `writers.py`。

**数据访问层**：前端 `window.DAO` 在页面加载时预取全部 `/api/v1/*` 数据，之后同步返回——这样原型页面的调用方式不用改。替换为真实 API 只是把 `data.js` 的实现换掉，页面与图表代码不动。

---

## 项目结构

```
ETF-Tracker/
├── app/
│   ├── config.py            # 持仓池定义、指数顺序、单位常量
│   ├── store.py             # SQLite WAL 连接与 12 张表 schema
│   ├── writers.py           # 幂等 upsert、ingest_run 记录
│   ├── flows.py             # 净申赎估算与多窗口汇总
│   ├── calendar.py          # 交易日历（akshare，含降级）
│   ├── raw_store.py         # 原始响应落盘，可追溯
│   ├── adapters/            # market.py（行情）、shares.py（份额/净值）
│   ├── ingest/              # validate.py（质量关卡）、jobs.py（采集任务）
│   ├── api/                 # queries.py（查询组装）、main.py（路由）
│   └── __main__.py          # CLI 入口
├── static/                  # index.html + js/ + vendor/echarts.min.js
├── docs/screenshots/        # 界面预览截图
├── data/                    # SQLite 数据库与原始响应（gitignore）
├── tests/test_core.py       # 核心不变量测试
└── openspec/                # 规范驱动开发（见下节）
    ├── config.yaml          # 项目背景与核心口径约束
    ├── specs/               # 已归档的系统规范（事实来源）
    └── changes/             # 进行中的变更提案
```

---

## 用 OpenSpec 做变更

项目用 [OpenSpec](https://github.com/Fission-AI/OpenSpec) 管理规范：改代码前先对齐"为什么改、改什么、怎么验"，规格随代码进 Git，跨会话不丢失。这对数据口径类改动尤其重要——`openspec/config.yaml` 里固化了份额接口、净申赎公式等核心约束。

**涉及数据口径、数据源、计算公式的改动**走完整流程：

```bash
# 1. 发起提案：生成 proposal.md / specs / design.md / tasks.md
/opsx:propose add-xxx

# 2. 审查上述文档，确认无误后再实现
/opsx:apply

# 3. 验证通过后归档，增量规范合并进主 specs
/opsx:archive
```

也可用 CLI：`openspec list` 看变更、`openspec show <name>` 看详情、`openspec validate <name>` 校验。

**日常小改**（修显示、调样式）不必建 change 目录，直接改，跑测试即可。命令行工具已全局安装（`@fission-ai/openspec`，v2.4.0），技能位于 `.agents/skills/`，并链接到 `.workbuddy/skills/` 与 `.codebuddy/skills/`。

---

## 验证

- **单元测试**（7 项）：幂等 upsert、空值拒绝、缺日留空、单位一致、校验规则、多窗口汇总
- **端到端**：真实采集 → SQLite → FastAPI → 三个页面，无头浏览器截图确认渲染
- **手算校验**：净申赎公式与库内结果逐日一致
- **质量自检**：`成交额 / (成交量 × 100) ≈ 收盘价` 拦截单位错误；未来日期、价格一致性异常均被拒绝

---

## 已知限制

1. **分钟线常缺**：东财 push2 限流频繁，当前环境未采集到。前端显示友好提示，限流恢复后执行 `python -m app minute`。
2. **深市份额回补窗口约 6 个月**：深交所日频接口超出窗口的早期日期无法回溯，相关问题日期留空不补零。
3. **净值首建库较慢**：全量拉取单只约 178 次分页请求，23 只耗时较长；日更已改为只拉近 7 天。
4. **历史失败记录**：数据状态页保留 2 条失败痕迹（进程中断、上游偶发 KeyError），相关数据已由后续任务补齐，以最新成功记录为准。
5. **两套预览**：静态原型在 `etf-dashboard-prototype/`，本项目访问 `http://127.0.0.1:8000/`。

---

## 许可

[Apache License 2.0](LICENSE)

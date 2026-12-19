# 阿里云 ECS 单机部署指南

[返回首页](../README.md) · 适用于使用 systemd 的 Linux 服务器

个人看板建议先用单台 ECS。Web 服务与采集任务分别运行，共用一份本地 SQLite 数据库。以下是配置示例，尚未在 ECS 实例上验收。

```text
浏览器 ── SSH 隧道或 HTTPS 反向代理 ── FastAPI 127.0.0.1:8000
                                        │
                                  SQLite + WAL
                                        ↑
systemd 定时器 ── 采集进程 ── 行情、份额、净值
```

## 1. 准备实例

- 可从 2 核、4 GB 内存起步，按采集峰值和磁盘增长调整。预装 Git、Python 3.13（含 venv）、SQLite CLI 和 OpenSSH。
- 使用本机持久化云盘，避免多台机器通过网络文件系统共享 WAL。将数据和代码分目录保存。
- 在[阿里云安全组](https://help.aliyun.com/zh/ecs/user-guide/start-using-security-groups)中仅允许管理地址访问 SSH，默认不开放 8000。确认出站可访问数据源。
- 示例假设新实例、空目录、可访问仓库的部署账号以及 sudo 权限。服务用户不需要 Git 凭据。

```bash
sudo useradd --system --create-home --shell /usr/sbin/nologin etftracker
sudo install -d -o etftracker -g etftracker -m 750 /var/lib/etf-tracker
sudo install -d -o "$(id -un)" -m 755 /opt/ETF-Tracker
git clone https://github.com/wuxian01/ETF-Tracker.git /opt/ETF-Tracker
cd /opt/ETF-Tracker
git rev-parse HEAD
python3.13 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

核对检出的版本。服务用户需能读取代码并执行解释器，建议使用系统级 Python 3.13。将以下内容保存为 `/etc/etf-tracker.env`，由 root 管理。

```ini
TZ=Asia/Shanghai
ETF_DATA_DIR=/var/lib/etf-tracker
ETF_HOST=127.0.0.1
PORT=8000
```

## 2. 首次建库

在项目目录执行。迁移已有数据库时，先按第 5 节恢复备份，跳过新库初始化。

```bash
cd /opt/ETF-Tracker
sudo -u etftracker env TZ=Asia/Shanghai ETF_DATA_DIR=/var/lib/etf-tracker .venv/bin/python -m app init
sudo -u etftracker env TZ=Asia/Shanghai ETF_DATA_DIR=/var/lib/etf-tracker .venv/bin/python -m app catchup 10
```

检查日历来源及各步骤的状态和行数。新库可能只覆盖部分日期。若上游限流，稍后再补采。

## 3. 常驻服务与定时更新

将下面三个文件分别保存到 `/etc/systemd/system/`。

**etf-tracker.service**

```ini
[Unit]
Description=ETF Tracker dashboard
After=network-online.target

[Service]
User=etftracker
WorkingDirectory=/opt/ETF-Tracker
EnvironmentFile=/etc/etf-tracker.env
ExecStart=/opt/ETF-Tracker/.venv/bin/python -m app serve
Restart=on-failure
RestartSec=5
UMask=0027

[Install]
WantedBy=multi-user.target
```

**etf-update.service**

```ini
[Unit]
Description=ETF Tracker daily collection
Wants=network-online.target
After=network-online.target

[Service]
Type=oneshot
User=etftracker
WorkingDirectory=/opt/ETF-Tracker
EnvironmentFile=/etc/etf-tracker.env
ExecStart=/opt/ETF-Tracker/.venv/bin/python -m app update
UMask=0027
```

**etf-update.timer**

```ini
[Unit]
Description=ETF Tracker evening collection

[Timer]
OnCalendar=Mon..Fri *-*-* 21:30:00 Asia/Shanghai
Persistent=true

[Install]
WantedBy=timers.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now etf-tracker.service etf-update.timer
systemctl list-timers etf-update.timer
curl -fsS http://127.0.0.1:8000/api/v1/meta
curl -fsS http://127.0.0.1:8000/api/v1/runs
```

定时器按北京时间工作日晚间触发，节假日可能重复更新上一交易日。不要同时启用 cron。定期用第 2 节的相同用户和环境执行 `calendar` 刷新日历。不要把采集逻辑放进 Web 启动流程。

## 4. 访问与巡检

**个人访问**建议在自己的电脑执行以下命令，将用户名和地址替换为实际值。保持连接，浏览器打开 [看板](http://127.0.0.1:18000/)。

```bash
ssh -N -L 127.0.0.1:18000:127.0.0.1:8000 user@ecs-host
```

**域名访问**可使用 Nginx。应用没有内置登录。先配置域名、有效证书和密码文件，再放行受限来源的 443。以下为 HTTPS 站点示例，替换域名及文件路径，确保代理用户能读取密码文件。

```nginx
server {
    listen 443 ssl;
    server_name etf.example.com;
    ssl_certificate /etc/nginx/tls/fullchain.pem;
    ssl_certificate_key /etc/nginx/tls/privkey.pem;
    location / {
        auth_basic "ETF Tracker";
        auth_basic_user_file /etc/nginx/etf.htpasswd;
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
    }
}
```

启用站点后执行 `sudo nginx -t && sudo systemctl reload nginx`。确认未登录请求访问首页和 API 都返回 401。对外分享前核实行情源的再分发许可。

**盘后检查**用 `sudo journalctl -u etf-update.service -n 50` 查看任务输出。进程正常退出也可能有部分采集失败。检查目标日、缺失数和净申赎覆盖，次日用 `catchup` 补采。

## 5. 备份、升级与回滚

使用 [SQLite CLI](https://sqlite.org/cli.html) 的在线备份命令，避免只复制运行中的主库文件而遗漏 WAL 中的数据。

```bash
sudo install -d -o etftracker -g etftracker -m 700 /var/backups/etf-tracker
backup="/var/backups/etf-tracker/etf-$(date +%Y%m%d-%H%M%S).db"
sudo -u etftracker sqlite3 /var/lib/etf-tracker/etf.db ".backup '$backup'"
sudo -u etftracker sqlite3 "$backup" 'PRAGMA integrity_check;'
```

1. 确认返回 `ok`，另存加密异机副本。按需单独备份原始文件与服务配置。定期在隔离目录演练恢复。
2. 升级前记录当前提交，暂停定时器，等采集结束，停止 Web，再备份。切换到已审核版本，安装对应依赖。不要在生产库上试验迁移。
3. 恢复时保留故障目录，将已校验的备份复制到新的持久化目录并命名为 `etf.db`。确保目录和文件归服务用户所有，更新环境文件中的 `ETF_DATA_DIR`，避免混用旧 WAL 文件。
4. 回滚时同时恢复匹配的代码与依赖。启动 Web，检查首页、目标日期及份额覆盖，确认无误后重新启动定时器。

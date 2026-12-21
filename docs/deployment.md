# ETF-Tracker v0.2.1 · PostgreSQL 17

[返回首页](../README.md) · [架构决策](architecture.md) · [v0.2.0 验收记录](v0.2.0.md)

当前交付为 Docker Compose 单机开发环境。只在本机回环地址发布端口。阿里云 ECS 的生产配置仍需预发布演练。

| 服务 | 运行方式 | 状态检查 |
| --- | --- | --- |
| db | PostgreSQL 17，命名卷 pgdata，默认 127.0.0.1:55432 | pg_isready |
| migrate | Alembic 一次性升级，等待 db 就绪 | 正常结束为 Exited (0) |
| web | FastAPI 和原生页面，默认 127.0.0.1:18020 | /api/v1/meta |
| collector | 按需启动的采集命令，原始样本保存在 raw 卷 | 检查命令输出和 /api/v1/runs |

## 首次启动

在项目根目录执行。使用 Docker Compose v2、OpenSSL 和 POSIX shell，先确认端口未被占用。开发配置使用独立随机密码，避免将密码放进命令历史、镜像或提交。Docker Engine 需要能访问镜像源和 PyPI。

```bash
test -f .env || (umask 077 && printf 'POSTGRES_PASSWORD=%s\n' "$(openssl rand -hex 24)" > .env)
docker compose config --quiet
docker compose build web
docker compose up -d --no-build web
docker compose ps -a
docker compose run --rm collector init
curl -fsS http://127.0.0.1:18020/api/v1/meta
```

Web、迁移和采集复用同一应用镜像。已有数据卷时，修改 .env 不会自动修改数据库内的密码。端口冲突时在 .env 设置 ETF_PG_PORT 或 ETF_WEB_PORT。不要在同一 Docker 主机上用相同项目名启动两套不同版本。

打开 [本地看板](http://127.0.0.1:18020/)。初次只写入基础信息和日历。历史成交、份额与净值需另行采集。检查日历输出中的 approximate，若为 true，先排查来源并重新执行 calendar。

```bash
docker compose run --rm collector catchup 10
docker compose run --rm collector update
docker compose logs --tail 60 migrate web
docker compose exec -T db psql -U etf -d etf -c 'TABLE alembic_version'
```

采集进程持有 PostgreSQL 会话锁。重复任务会显示 skipped。命令正常结束也可能有部分标的失败，请检查各步骤状态。日常暂停用 `docker compose stop`，重新启动用 `docker compose up -d --no-build web`。不要使用删除卷的选项。如需导入旧 SQLite 数据，请按 [历史迁移与恢复演练](history-migration.md) 使用独立候选库。正常启动不读取旧文件。

## 本地开发与测试

只运行数据库也可以开发。下例使用 Python 3.13 及本项目生成的可信 .env。忽略外部提供的脚本和不可信配置。外部数据库可直接设置 DATABASE_URL，格式为 postgresql+psycopg://用户:密码@主机:端口/数据库，特殊字符需进行 URL 编码。

```bash
docker compose up -d --wait db
python3.13 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
. ./.env
export TZ=Asia/Shanghai
export DATABASE_URL="postgresql+psycopg://etf:${POSTGRES_PASSWORD}@127.0.0.1:${ETF_PG_PORT:-55432}/etf"
.venv/bin/python -m alembic upgrade head
.venv/bin/python -m alembic current
.venv/bin/python -m app init
```

初次测试时创建专用空库，已有 etf_test 时跳过第一行。不要在生产实例运行测试。每个数据库用例创建随机 schema，只清理自己创建的 schema。测试使用固定行情样本，无需访问金融网站。

```bash
docker compose exec -T db createdb -U etf etf_test
export TEST_DATABASE_URL="${DATABASE_URL}_test"
.venv/bin/python -m pytest tests/ -q
```

需要在宿主机调试 Web 时执行 `.venv/bin/python -m app serve --port 18021`。运行中不要让多个版本同时写入同一业务库。

## 备份、升级与恢复

升级前暂停调度，等待采集退出，先记录提交和 Alembic 版本。下列命令以开发实例为例，备份保存到仓库外。恢复演练使用新建空库，禁止覆盖业务库。

```bash
set -e
umask 077
stamp=$(date +%Y%m%d_%H%M%S)
backup="$HOME/etf-$stamp.dump"
docker compose exec -T db pg_dump -U etf -Fc etf > "$backup"
restore_db="etf_restore_$stamp"
docker compose exec -T db createdb -U etf "$restore_db"
docker compose exec -T db pg_restore --exit-on-error -U etf -d "$restore_db" < "$backup"
docker compose exec -T db psql -U etf -d "$restore_db" -c 'TABLE alembic_version' -c 'SELECT count(*) FROM instrument'
```

核对源库、恢复库的日期范围、行数、资金汇总和最近任务。另行留存原始文件、角色及服务配置。确认备份可恢复后再重新构建和升级。失败时暂停新写入，保留现有卷，恢复匹配版本的应用及数据库。基线降级到 base 会删除业务表，仅供隔离测试。

## ECS 部署前检查

- 当前 Compose 使用单个开发管理员账号。正式上线前分离迁移、写入、只读角色，以密钥服务注入凭据，移除数据库端口映射。云盘保存数据库卷，每日加密异机备份。
- 个人预览可通过 SSH 隧道访问 18020。看板没有内置认证，安全组仅允许管理地址访问 SSH。域名入口配置 Nginx、HTTPS 和鉴权后再开放 443，验证未登录请求无法访问页面及 API。
- 定时采集建议由单个 systemd timer 按北京时间触发，服务工作目录为部署目录，命令为 `docker compose run --rm -T collector update`。检查晚间未披露数据并安排补采。macOS 模板见 [launchd 示例](com.etftracker.daily.plist)，使用前替换目录和 Docker 路径。
- 发布前验证数据源访问、分发权限、重启恢复、失败告警、备份时效与实际恢复时间。预发布和正式环境使用独立凭据、网络和卷。

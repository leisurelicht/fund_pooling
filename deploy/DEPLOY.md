# 部署指南（单机 Docker Compose）

本项目的交付形态是 **两个镜像 / 两个容器**（`postgres` + `web`），`web` 镜像同时包含
Vue 前端构建产物与 Django 后端，所以部署一台机器 + 一个反向代理即可。

```
                 ┌──────────── 宿主机（Linux VPS / 旧电脑 / 迷你主机）─────────────┐
 Internet ──443──▶│ Caddy（HTTPS、域名）     或     Cloudflare Tunnel              │
                 │        │ 转发 127.0.0.1:8000        （无公网 IP 时）           │
                 │        ▼                                                     │
                 │ web 容器（Gunicorn：/ 静态前端 + /api + /admin）              │
                 │        │ compose 内网                                         │
                 │        ▼                                                     │
                 │ db 容器（PostgreSQL，数据在本地 ./database）                   │
                 └──────────────────────────────────────────────────────────────┘
```

相关文件：

| 文件 | 用途 |
| --- | --- |
| `docker-compose.yml` | 基础编排（本地开发 / 单机部署共用） |
| `deploy/docker-compose.prod.yml` | 生产覆盖：只监听 127.0.0.1、不暴露数据库端口、资源限额 |
| `deploy/env.production.example` | 生产 `.env` 模板（含 Cookie / 限流等安全项） |
| `deploy/deploy.sh` | 一键部署脚本（备份 → 构建/拉取 → 启动 → 健康检查） |
| `deploy/Caddyfile` | Caddy 反代模板（自动 HTTPS） |

## 1. 先选部署形态

| 形态 | 适用 | 入口 | 需要域名 / 证书 |
| --- | --- | --- | --- |
| **A. 只局域网** | 家里 / 办公室内部使用 | `make up`，访问 `http://内网IP:8000` | 不需要 |
| **B. 公网 + Caddy** | 有公网 IP 或能端口转发 | 生产编排 + Caddy | 需要 |
| **C. 公网 + Cloudflare Tunnel** | 家庭宽带无公网 IP（CGNAT） | 生产编排 + `cloudflared` | 需要（托管在 Cloudflare） |

先按 A 跑通，再决定要不要往 B / C 走——局域网形态不需要任何证书和域名配置。

> 只有 B / C 才用 `deploy.sh`。形态 A 用基础编排 `make up`，
> 因为生产覆盖会强制 `DJANGO_SECURE_COOKIES=true`，纯 HTTP 访问会登录不上。

## 2. 硬件与系统准备

### 2.1 硬件检查

```bash
uname -m      # 必须是 x86_64 或 aarch64；i686 / armv7（32 位）跑不了官方镜像
free -h       # 建议 ≥ 4G；2G 也能跑，但要调小 Gunicorn 与数据库
df -h /       # 建议 ≥ 20G，优先 SSD
```

- 系统：**Debian 12/13** 或 **Ubuntu 22.04/24.04 的 server 版**，不装桌面环境
- 树莓派：必须刷 **64 位** Raspberry Pi OS；镜像需为 `linux/arm64`
- 旧电脑：优先 SSD；HDD 也能跑（本项目数据库只有几 MB），但写入延迟明显

### 2.2 系统初始化

```bash
sudo apt update && sudo apt upgrade -y
sudo apt install -y curl ca-certificates ufw git smartmontools

# 时区：影响日志时间与 pg_dump 文件名
sudo timedatectl set-timezone Asia/Shanghai

# 防火墙：只留 SSH / HTTP / HTTPS（走 Tunnel 时不需要 80/443）
sudo ufw allow 22/tcp
sudo ufw allow 80,443/tcp
sudo ufw enable

# Docker + Compose 插件
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker "$USER"
newgrp docker
docker compose version      # 必须 ≥ 2.24（生产覆盖用到 !reset / !override）
```

### 2.3 长期开机的机器必须处理

| 项 | 做法 | 不做的后果 |
| --- | --- | --- |
| 断电后自动开机 | BIOS 里把 `Restore on AC Power Loss` / `AC Back` 设为 `Power On` | 停电恢复后机器一直关着 |
| 禁用休眠 | `sudo systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target` | 一段时间没人访问，机器睡着 |
| 磁盘健康 | `sudo smartctl -H /dev/sda`（旧机械盘重点看重新分配扇区） | 坏盘导致数据库损坏 |
| 散热与 UPS | 清灰；条件允许配 UPS | 高温降频、写入中断 |

## 3. 获取代码与目录

```bash
sudo mkdir -p /srv/fund_pooling && sudo chown "$USER" /srv/fund_pooling
git clone git@github.com:leisurelicht/fund_pooling.git /srv/fund_pooling
cd /srv/fund_pooling
```

`database/` 与 `backup/` 由 `deploy.sh` 自动创建；Linux 上它会在「无密码 sudo 可用」时
自动修正数据目录属主，否则给出手工命令：

```bash
mkdir -p database && sudo chown -R 999:999 database
```

> macOS 的 Docker Desktop 会自动映射权限，Linux 不会。postgres 容器以 uid 999 运行，
> 属主不对会导致 `initdb: could not change permissions of directory` 或容器反复重启。

## 4. 配置 `.env`

```bash
cp deploy/env.production.example .env
chmod 600 .env
vi .env
```

服务器上**必须修改**的项：

| 变量 | 说明 |
| --- | --- |
| `DJANGO_SECRET_KEY` | 生成：`python3 -c "import secrets; print(secrets.token_urlsafe(50))"`；留着 `change-me` 会被脚本直接拒绝 |
| `POSTGRES_PASSWORD` | 强密码 |
| `DJANGO_ALLOWED_HOSTS` | `你的域名,127.0.0.1`；`127.0.0.1` 供容器 HEALTHCHECK 与本机探活，漏了会卡在健康检查 |
| `CSRF_TRUSTED_ORIGINS` | `https://你的域名`（局域网形态可留空） |
| `PGDATA_HOST_PATH` | `/srv/fund_pooling/database`（不要用云同步目录） |
| `BACKUP_HOST_PATH` | `/srv/fund_pooling/backup` |
| `WEB_PORT` | 默认 `8000`（仅本机监听，供反代） |

按形态可选的项：

| 变量 | 说明 |
| --- | --- |
| `DJANGO_SECURE_COOKIES` | 默认 `true`（HTTPS）。**局域网纯 HTTP 时设为 `false`**，否则登录会话不保存 |
| `APP_VERSION` | 镜像 tag，发布时递增便于回滚 |
| `WEB_IMAGE` | 镜像仓库模式，如 `ghcr.io/you/fund_pooling/web`；设了它脚本自动走 `--pull` |
| `GUNICORN_WORKERS` | 默认生产 3，小机器设 2 |
| `DJANGO_SUPERUSER_*` | 首次启动自动创建后台管理员 |
| `CONTAINER_PROXY` | 容器出站代理；服务器无法直连 `www.googleapis.com` 时（Google 登录）才需要 |

`DJANGO_DEBUG` 无需修改，`docker-compose.yml` 中已固定为 `false`。

## 5. 首次部署与日常发布

### 5.1 形态 A：局域网（`make up`）

```bash
# .env 里把 ALLOWED_HOSTS 改成内网 IP，例如：
# DJANGO_ALLOWED_HOSTS=192.168.1.10,127.0.0.1

make up        # 基础编排：web 监听 0.0.0.0:8000，局域网可访问
```

访问 `http://192.168.1.10:8000`。想固定 IP 可在路由器上做 DHCP 保留。

### 5.2 形态 B / C：生产编排（`deploy.sh`）

```bash
./deploy/deploy.sh --skip-backup       # 首次部署
# 或
make deploy ARGS="--skip-backup"
```

脚本会依次：检查 `.env`（拒绝 `change-me`）→ 准备目录（Linux 修正属主）→ 部署前备份
（首次自动跳过，成功后清理过期 dump）→ 构建/拉取镜像 → `up -d --wait` → 带正确 `Host`
头的 `/api/core/health/` 检查。首次启动 entrypoint 自动执行数据库迁移。

日常发布：

```bash
git pull
make deploy                   # 自动备份 → 构建 → 更新 → 健康检查
```

常用参数：

| 参数 | 说明 |
| --- | --- |
| `--build` | 强制在服务器构建镜像 |
| `--pull` | 强制从镜像仓库拉取 |
| `--git` | 先执行 `git pull --ff-only` |
| `--skip-backup` | 跳过部署前备份（首次部署会自动跳过） |
| `--dry-run` | 只打印将执行的命令，可先演练一遍 |

不放心时先跑 `./deploy/deploy.sh --dry-run`：备份、构建、启动、健康检查的每条命令都会
打印出来，但不做任何修改。

### 5.3 镜像仓库模式（推荐用于正式环境）

CI 负责构建推送，服务器只拉取：

```bash
# CI（注意架构：x86 服务器用 linux/amd64，树莓派用 linux/arm64）
docker buildx build --platform linux/amd64 \
  -t ghcr.io/you/fund_pooling/web:1.2.0 --push .

# 服务器 .env：APP_VERSION=1.2.0、WEB_IMAGE=ghcr.io/you/fund_pooling/web
./deploy/deploy.sh --pull
```

> Mac（Apple Silicon）本地构建的镜像是 `linux/arm64`，**不能直接给 x86 服务器用**。
> 反过来也一样。跨架构时要么在目标机原生构建，要么用 `buildx --platform` 指定。

## 6. 反向代理与 HTTPS（形态 B）

宿主机上用 **Caddy**：它自动申请并续期 Let's Encrypt 证书，[`Caddyfile`](Caddyfile) 里
已经配好 HSTS 等安全头，只需换域名。

```bash
sudo cp deploy/Caddyfile /etc/caddy/Caddyfile
sudo sed -i 's/fund.example.com/你的域名/' /etc/caddy/Caddyfile
sudo caddy validate --config /etc/caddy/Caddyfile
sudo systemctl restart caddy
```

Caddy 把请求转发到 `127.0.0.1:${WEB_PORT}`，并传递 `Host` 与 `X-Forwarded-Proto`；
后端已配置 `SECURE_PROXY_SSL_HEADER`，HTTPS 判定与 CSRF 校验才能正确工作。

> 项目只维护 Caddy 一份模板。若服务器上已有 nginx 且不便引入 Caddy，手写时至少保证：
> `proxy_set_header Host $host;`、`proxy_set_header X-Forwarded-Proto $scheme;`，
> 以及 `Strict-Transport-Security` / `X-Content-Type-Options` / `Referrer-Policy` 三个响应头。

局域网形态可跳过本节；若想给手机 / PWA 用 HTTPS，可让 Caddy `tls internal` 自签，
设备需安装一次根证书。

## 7. 没有公网 IP 时：Cloudflare Tunnel（形态 C）

家庭宽带普遍是 CGNAT，没有公网 IP。用 Cloudflare Tunnel 把 `127.0.0.1:8000` 暴露出去：
隧道由本机**主动出站**建立，不需要端口转发，也不暴露家庭公网 IP。

前提：域名已托管在 Cloudflare（免费套餐即可），本机安装 `cloudflared`。

```bash
cloudflared tunnel login
cloudflared tunnel create fund-pooling
cloudflared tunnel route dns fund-pooling fund.example.com

cat > ~/.cloudflared/config.yml <<'EOF'
tunnel: <隧道 ID>
credentials-file: /Users/<用户名>/.cloudflared/<隧道 ID>.json

ingress:
  - hostname: fund.example.com
    service: http://127.0.0.1:8000
  - service: http_status:404      # 未匹配的请求一律 404，不暴露其它服务

# 大陆家宽对 QUIC/UDP 的 QoS 较严，强制 HTTP/2 over TCP 更稳
protocol: http2
EOF

chmod 600 ~/.cloudflared/*.json
cloudflared tunnel run fund-pooling
```

开机自启：`sudo cloudflared service install`（读取 `~/.cloudflared/config.yml`）。

要点：

- **不要用 `*.trycloudflare.com` 临时隧道承载正式数据**：无认证，URL 泄露即全站公开
- web 必须只监听 `127.0.0.1`；`RealIPMiddleware` 只在请求来自回环地址时才采信
  `CF-Connecting-IP` / `X-Forwarded-For`，否则限流可被伪造 IP 绕过
- 强烈建议用 Cloudflare Access（Zero Trust 免费版，50 用户）罩住后台：
  `Access → Applications → Add → Path: fund.example.com/admin` → `Policy: Allow → Emails: 你的邮箱`
- 免费套餐不允许当视频 / 大文件分发 CDN（自助订阅条款 2.8）
- TLS 在 Cloudflare 边缘终结，敏感数据对 Cloudflare 可见；需要端到端加密要在应用层自行处理
- 家里断电 / 断网 / 机器睡眠即下线

## 8. 验证清单

```bash
docker compose -f docker-compose.yml -f deploy/docker-compose.prod.yml ps
curl -fsS -H "Host: 你的域名" http://127.0.0.1:8000/api/core/health/   # {"status":"ok",...}
curl -fsS https://你的域名/api/core/health/
```

- 浏览器访问 `https://你的域名/` 应看到前端看板
- `https://你的域名/admin/` 能打开登录页（先 `docker compose exec web python manage.py createsuperuser`）
- `docker compose ... logs web` 无 traceback
- 端口检查：`ss -tlnp | grep -E '8000|5432'` 只应出现 127.0.0.1:8000

## 9. 升级与回滚

```bash
# 升级（脚本自动先备份）
git pull
./deploy/deploy.sh

# 回滚代码 / 镜像（数据库迁移不可逆，回滚前确认兼容或用备份恢复）
git checkout <旧 commit>
APP_VERSION=1.1.0 ./deploy/deploy.sh --pull --skip-backup
```

## 10. 备份、恢复与监控

部署前脚本会自动备份到 `BACKUP_HOST_PATH`，并按 `BACKUP_KEEP_DAYS`（默认 14 天）清理。
手动操作：

```bash
make backup                  # 立即备份一次（deploy.sh 每次部署前也会自动备份）
make backup-list             # 列出备份文件
make restore FILE=fund_pooling-20260101-030000.dump
```

定时备份与健康检查（cron，注意 `%` 需转义）：

```cron
15 3 * * * cd /srv/fund_pooling && docker compose exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > "/srv/fund_pooling/backup/fund_pooling-$(date +\%Y\%m\%d).dump"

*/5 * * * * curl -fsS http://127.0.0.1:8000/api/core/health/ >/dev/null 2>&1 || echo "[$(date)] fund_pooling down" >> /var/log/fund_pooling-alert.log
```

异地一份（换成你的 NAS / 云盘挂载点）：

```bash
rsync -a --delete /srv/fund_pooling/backup/ user@nas:/volume1/backup/fund_pooling/
```

生产环境务必再同步一份到异地——旧电脑 / VPS 的磁盘是整套系统里最容易坏的部件。

## 11. 日常维护

```bash
# 每周：系统补丁
sudo apt update && sudo apt upgrade -y

# 每月：基础镜像补丁（postgres / python / node）
docker compose -f docker-compose.yml -f deploy/docker-compose.prod.yml build --pull
docker compose -f docker-compose.yml -f deploy/docker-compose.prod.yml up -d

docker stats --no-stream     # 看内存占用；小机器容易吃紧
sudo journalctl --vacuum-size=200M   # 需要时清理系统日志
```

容器日志已由 compose 限制为每个容器 10 MB × 3 份，不会写爆磁盘。

## 12. 排错

| 现象 | 原因 / 处理 |
| --- | --- |
| db 反复重启，`could not change permissions` | `database/` 未 `chown 999:999`（见第 3 节） |
| 访问域名返回 400 Bad Request | `.env` 的 `DJANGO_ALLOWED_HOSTS` 没加域名 |
| 部署卡在健康检查 / 容器 `unhealthy` | `DJANGO_ALLOWED_HOSTS` 漏了 `127.0.0.1`：容器 HEALTHCHECK 与脚本探活都走本机回环 |
| 局域网 http 登录后立刻掉线 | `DJANGO_SECURE_COOKIES=true` 但走纯 HTTP；局域网部署改为 `false` |
| 脚本提示 `change-me` 占位值并中止 | `.env` 仍是模板默认值，先换 `DJANGO_SECRET_KEY` / `POSTGRES_PASSWORD` |
| 数据目录属主报错 | 执行脚本给出的 `sudo chown -R 999:999 <PGDATA_HOST_PATH>`，或配置 sudo 免密 |
| 502 Bad Gateway | web 容器未起或端口不对：`docker compose ... ps`、`logs web` |
| 登录后台提示 CSRF 失败 | `CSRF_TRUSTED_ORIGINS` 没配 `https://域名` |
| 健康检查一直失败 | 首次启动较慢；看 `logs db`，确认数据库已 healthy |
| `!reset` 解析报错 | Compose < 2.24，升级 Docker Compose |
| SELinux 机器启动失败 | bind mount 加 `:z`：`"${PGDATA_HOST_PATH}:/var/lib/postgresql/data:z"` |
| 构建时 OOM | 内存不足，加 swap 或改用镜像仓库模式 |
| 磁盘满导致数据库异常 | `df -h` 看根分区；清理旧 dump / `docker image prune` |
| 断电后机器没自己启动 | BIOS 的 `Restore on AC Power Loss` 没开 |
| 证书申请失败（公网） | 80/443 是否放行、域名是否解析到本机；CGNAT 下改用 Tunnel |

## 13. 上线安全清单

- [ ] `DJANGO_SECRET_KEY`、`POSTGRES_PASSWORD` 已换成随机强值（不是 `change-me`）
- [ ] `.env` 权限 600，且不在 git 里
- [ ] `DJANGO_ALLOWED_HOSTS`、`CSRF_TRUSTED_ORIGINS` 只包含正式域名
- [ ] 8000 / 5432 没有暴露到公网（只监听 127.0.0.1）
- [ ] 反向代理已启用 HTTPS，并设置 HSTS（Caddy 模板已包含）
- [ ] 防火墙只开放 22 / 80 / 443（走 Tunnel 时只需 22）
- [ ] 已配置异地备份与恢复演练
- [ ] 定期 `docker compose ... build --pull` 更新基础镜像（postgres / python / node 补丁）
- [ ] `DJANGO_SECURE_COOKIES=true`（`DEBUG=false` 时默认生效），HTTPS 下 Cookie 带 `Secure`
- [ ] `FORWARDED_ALLOW_IPS` / `TRUSTED_PROXY_IPS` 保持回环地址，**不要设成 `*`**
- [ ] 登录限流生效：连续错误密码超过阈值应返回 429
- [ ] `/api/core/system/` 匿名访问返回 403（仅管理员可见）
- [ ] 后台 `/admin/` 已用 Cloudflare Access 或 IP 白名单保护
- [ ] 未使用 `*.trycloudflare.com` 临时隧道承载正式数据

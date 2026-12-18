# Fund Pooling · 基金管理平台

Django + Vue 3 + PostgreSQL 的全栈项目骨架，使用 **uv** 管理 Python 版本与依赖、
**Docker Compose** 编排两个独立镜像（数据库 / 服务）。
数据库文件存放在**本地 `./database`**，
`pg_dump` 备份写入宿主机上由 `BACKUP_HOST_PATH` 指定的目录。

- 后端：Django 6.1 + Django REST framework
- 前端：Vue 3 + Vite + TypeScript
- 数据库：PostgreSQL 17
- 依赖：uv（`pyproject.toml` + `uv.lock`）
- 部署：Docker + Docker Compose，`db` / `web` 两个镜像分离开

---

## 1. 架构

```
浏览器
  │  HTTP :8000
  ▼
┌──────────────────────────── web 容器（镜像 fund_pooling/web）────────────────────────────┐
│ Gunicorn（config.wsgi:application）                                                      │
│  ├── /            → Vue SPA（构建产物在 staticfiles，由 WhiteNoise 提供 /static/ 资源）    │
│  ├── /api/core/   → 核心接口（/api/core/health/、/api/core/system/）                     │
│  ├── /api/auth/   → 登录与会话                                                         │
│  ├── /api/channels/  → 预置目录、个人渠道及归档管理                                     │
│  ├── /api/market-data/ → 共享资产、价格与汇率                                          │
│  ├── /api/sips/      → 定投计划、排期与执行进度                                         │
│  ├── /api/snapshots/ → 每日快照查询与区间重算                                           │
│  ├── /api/preferences/ → 账号外观与行情同步开关                                         │
│  ├── /api/transactions/ → 交易流水、成交确认、转移与导出                               │
│  ├── /api/quote-sync/ → 行情同步与任务状态                                             │
│  ├── /api/portfolio/ → 总览、持仓与资产详情                                             │
│  ├── /api/analytics/ → 累计收益走势与月度收益                                           │
│  ├── /api/data-management/ → 个人账本统计与清空                                         │
│  ├── /admin/      → Django Admin                                                         │
│  └── /static/     → WhiteNoise（Vue 资源 + admin 静态文件）                               │
└───────────────────────────────────────┬──────────────────────────────────────────────────┘
                                        │  TCP 5432（compose 内部网络）
                                        ▼
┌───────────────────────── db 容器（官方镜像 postgres:17-alpine）──────────────────────────┐
│ /var/lib/postgresql/data/pgdata（容器唯一挂载点）                                        │
└───────────────────────────────────────┬──────────────────────────────────────────────────┘
                                        │ bind mount
                                        ▼
                        ./database/pgdata（本地磁盘，运行中的数据）

make backup（宿主机执行）── pg_dump 标准输出重定向 ──▶ $BACKUP_HOST_PATH（宿主机备份目录）
                            （容器不需要挂载备份目录，只存 .dump，可随时重建）
```

两个镜像分别构建、分别部署：

| 镜像                     | 容器               | 说明                                                                |
| ------------------------ | ------------------ | ------------------------------------------------------------------- |
| `postgres:17-alpine`     | `fund_pooling_db`  | 数据库，数据落在本地 `./database`，备份输出到宿主机备份目录         |
| `fund_pooling/web:0.1.0` | `fund_pooling_web` | 多阶段构建：Node 构建前端 → uv 安装依赖 → Python slim 运行 Gunicorn |

web 只在 db 通过健康检查后启动，启动脚本自动执行数据库迁移。

## 2. 目录结构

```
fund_pooling/
├── Dockerfile                 # 三阶段构建（前端 / 依赖 / 运行时），构建上下文为仓库根目录
├── docker/
│   ├── entrypoint.sh          # 等待 DB → migrate → 启动 Gunicorn
│   └── wait_for_db.py
├── backend/
│   ├── config/                # Django 配置：settings / urls / wsgi / asgi
│   ├── core/                  # 健康检查、系统信息、SPA 兜底
│   ├── accounts/              # 登录与会话
│   ├── preferences/           # 每个账号的主题、涨跌配色和行情同步开关
│   ├── channels/              # 用户购买渠道及 /api/channels/ 接口
│   ├── market_data/           # 资产字典、产品规则、交易日历、行情源及共享报价
│   ├── sips/                  # 定投计划、排期、扣款名额、对账与调度命令
│   ├── snapshots/             # 日结、区间收益、重算、行情依赖与回补
│   ├── transactions/          # 交易流水、状态历史、回单、份额与成本重放、导出
│   ├── quote_sync/            # 按持仓、定投和快照缺口同步行情，记录任务结果
│   ├── analytics/             # 年化收益、日结收益走势与月度统计
│   ├── data_management/       # 个人账本统计、清空与演示数据命令
│   ├── portfolio/             # 持仓、总览和个人资产详情
│   │   ├── domain/            # 持有区间、行情依据和持仓估值
│   │   ├── services/          # 读取账本，组合总览、列表和详情
│   │   ├── views/             # 按业务拆分的接口
│   │   ├── serializers/       # 参数校验和响应结构
│   │   ├── tests/             # 测试与共享辅助类
│   │   └── urls.py            # /api/portfolio/ 路由
│   ├── gunicorn.conf.py
│   ├── manage.py
│   ├── pyproject.toml         # Python 依赖（uv）+ ruff / mypy 配置
│   ├── uv.lock                # 依赖锁定
│   └── .python-version        # 3.13
├── frontend/
│   ├── src/
│   │   ├── api/               # 接口封装（fetch + CSRF + 统一错误处理）
│   │   ├── auth/              # 登录状态（session）
│   │   ├── components/        # 按功能分组，entry/ 为全局记账入口
│   │   ├── composables/       # 页面状态、表单和提交重试
│   │   ├── stores/            # 跨页面共享的账本回执与刷新状态
│   │   ├── types/             # 业务类型
│   │   ├── utils/             # 精度计算、数字显示、日期、请求 ID
│   │   ├── router/            # 路由与登录守卫
│   │   ├── views/             # 路由页面
│   │   ├── App.vue            # 布局（顶栏、用户信息、退出登录）
│   │   ├── main.ts
│   │   └── style.css
│   ├── index.html
│   ├── package.json
│   ├── package-lock.json
│   └── vite.config.ts         # 开发代理 /api /admin /static → Django
├── docker-compose.yml         # db + web 编排（开发 / 单机共用）
├── deploy/
│   ├── docker-compose.prod.yml # 生产覆盖：仅监听 127.0.0.1、不暴露 5432、资源限额
│   ├── DEPLOY.md               # 部署指南（局域网 / 公网 / Tunnel + 排错 + 安全清单）
│   ├── deploy.sh               # 一键部署：备份 → 构建/拉取 → 启动 → 健康检查
│   ├── env.production.example  # 生产 .env 模板（复制到仓库根为 .env）
│   └── Caddyfile               # Caddy 反代模板（自动 HTTPS）
├── .vscode/
│   ├── settings.json          # Pylance 只做补全，类型提示交给 mypy 扩展
│   └── extensions.json        # 推荐扩展（Python / Pylance / mypy / ruff）
├── database/                  # 本地 PostgreSQL 数据（gitignore，绝不提交）
├── .env                       # 本机实际配置（gitignore，已生成）
├── .env.example               # 配置模板
├── .dockerignore
├── Makefile                   # 常用命令
└── README.md
```

## 3. 快速开始

前置条件：

- Docker Desktop 已安装并启动（本机文件共享需包含 `/Users`，默认即包含）
- 本地开发可选：uv（Python 3.13）、Node.js ≥ 22

```bash
cd ~/Code/fund_pooling

# 环境变量：本仓库已生成 .env（含随机密钥、本地数据目录、备份目录）
# 新克隆时执行：
cp .env.example .env        # 然后修改 SECRET_KEY / POSTGRES_PASSWORD / PGDATA_HOST_PATH / BACKUP_HOST_PATH

# 构建并启动 db + web
make up

# 查看状态 / 日志
make ps
make logs
```

访问地址：

| 地址                                   | 说明                                         |
| -------------------------------------- | -------------------------------------------- |
| http://localhost:8000                  | 前端看板（Vue SPA，需登录）                  |
| http://localhost:8000/login            | 登录页（未登录访问其他页面会自动跳转到这里） |
| http://localhost:8000/api/core/health/ | 健康检查（含数据库连通性）                   |
| http://localhost:8000/api/core/system/ | 运行环境信息（需管理员会话与 `X-User-Id`）  |
| http://localhost:8000/admin/           | Django 管理后台                              |

**登录与鉴权**：前端使用 Django Session 认证，支持**用户名或邮箱**登录
（邮箱不区分大小写；同一邮箱对应多个账号时会被拒绝，请改用用户名）。
未登录访问 `/` 等页面时，路由守卫会跳转 `/login?redirect=<原地址>`，
登录成功后回到原地址；已登录访问 `/login` 会自动回首页。

| 接口                | 方法 | 说明                                                  |
| ------------------- | ---- | ----------------------------------------------------- |
| `/api/auth/csrf/`   | GET  | 下发 CSRF Cookie（SPA 自动调用）                      |
| `/api/auth/me/`     | GET  | 首次识别会话可不传编号，未登录返回 401。已知编号时须核对 |
| `/api/auth/login/`  | POST | 登录（`username` 字段接受用户名或邮箱，+ `password`） |
| `/api/auth/logout/` | POST | 退出当前账号须携带编号，会话已结束时仍返回 204        |

**直接调用 API 时，请固定发起操作的账号。** 从登录响应或首次 `GET /api/auth/me/` 的
`user.id` 取得账号编号。所有受保护的 API 都要带上 `X-User-Id`，包括读取、下载、共享行情、
管理员系统信息和退出登录。例如编号为 42 时发送 `X-User-Id: 42`。继续使用原会话 Cookie，
写入还需 `X-CSRFToken`。服务器只用账号编号核对会话，不能通过改编号切换账本。

收到 `403` 且错误码为 `session_user_changed` 时，应停止当前操作。请确认登录账号后重新发起，
不要自动读取新编号并重试旧请求。网页会隐藏原账本，手动刷新后才会打开当前账号。
详见[多标签页账号校验](docs/accounts/accounts-auth-design.md#38-多标签页账号校验)。

创建账号（登录页使用的就是 Django 用户）：

```bash
make superuser
# 或：在 .env 里配置 DJANGO_SUPERUSER_USERNAME / PASSWORD / EMAIL 后重新 make up
```

停止（**不会**删除本地数据库与备份文件）：

```bash
make down
```

## 4. 数据存储与备份

### 4.1 运行数据：本地 `./database`

数据库文件放在**本地磁盘**，路径由 `.env` 的 `PGDATA_HOST_PATH` 决定：

```
PGDATA_HOST_PATH="/Users/Licht/Code/fund_pooling/database"
```

挂载关系：

```
宿主机 PGDATA_HOST_PATH  ──bind mount──▶  容器 /var/lib/postgresql/data
                                          └── PGDATA=/var/lib/postgresql/data/pgdata
                                          └── 实际文件 = PGDATA_HOST_PATH/pgdata
```

确认挂载生效：

```bash
ls -lh database/pgdata | head
docker compose exec db psql -U fund_pooling -d fund_pooling -c '\l'
```

### 4.2 备份：写入宿主机备份目录

`pg_dump` 输出由 `.env` 的 `BACKUP_HOST_PATH` 指定（宿主机路径，**不挂载进容器**）：

```
BACKUP_HOST_PATH="/path/to/backups/fund_pooling"          # 可指向本地磁盘、NAS 或云同步目录
```

- 格式：`pg_dump -Fc`（自定义格式，压缩 + 可按需选择恢复）
- 保留策略：`BACKUP_KEEP_DAYS`（默认 14 天），`make backup` 会删除更早的 dump
- 手动备份：`make backup`；查看：`make backup-list`；恢复：`make restore FILE=fund_pooling-xxx.dump`
- 需要时重复执行 `make backup` 即可；过期 dump 会按 `BACKUP_KEEP_DAYS` 自动清理

> 备份文件由宿主机直接写入（`pg_dump` 标准输出重定向），归属当前用户，可直接读取或拷走；
> 写入时先落 `.part` 再改名，失败不会留下半截 dump。容器只挂载数据卷，
> 因此更换备份目录（包括换到 NAS / 对象存储）只需要改 `.env`，不用重建容器。

### 4.3 迁移数据目录 / 清空数据库

更换数据目录：

```bash
make down
# 修改 .env 的 PGDATA_HOST_PATH，把旧 pgdata/ 整个拷贝到新目录
make up
```

> 若此前数据曾放在云同步目录（早期配置），迁移后旧目录会以 `pgdata.migrated-*` 的形式保留，
> 确认本地运行无误后可自行删除。

彻底清空数据库（**危险**）：

```bash
make down
rm -rf database/pgdata
make up
```

## 5. 本地开发（热更新，不重建镜像）

`.env` 中 `DJANGO_DEBUG=true` 只对本地 `runserver` 生效；docker compose 会强制覆盖为 `false`。
Django 配置会自动加载仓库根目录的 `.env`。

```bash
make dev-db        # 1. 只启动数据库容器（127.0.0.1:5432）
make dev-backend   # 2. 本地 Django，自动重载 → http://localhost:8000
make dev-frontend  # 3. Vite 热更新 → http://localhost:5173
```

Vite 会把 `/api`、`/admin`、`/static` 代理到 `http://127.0.0.1:8000`，前端无需处理跨域。

开发环境的普通 API 也返回 JSON，避免 HTML 错误页显示当前会话的用户名。
需要交互式调试时，可在 `DJANGO_DEBUG=true` 下打开以下文档页面。

- http://localhost:8000/api/docs/ Swagger UI
- http://localhost:8000/api/redoc/ Redoc
- http://localhost:8000/api/schema/ OpenAPI 3 schema（JSON / YAML）

文档路由只在 `API_DOCS_ENABLED` 为真时注册（默认跟随 `DJANGO_DEBUG`），生产环境不暴露；
Swagger UI 的 JS / CSS 由 `drf-spectacular-sidecar` 作为本地静态资源提供，不依赖公网 CDN。

后端依赖管理（uv）：

```bash
cd backend
uv sync                 # 安装依赖（含 dev）
uv add <package>        # 新增依赖并更新 uv.lock
uv run python manage.py <command>
uv run ruff check .
```

新建业务 app：

```bash
cd backend
uv run python manage.py startapp fund apps/fund
# 把 "apps.fund" 加入 config/settings.py 的 INSTALLED_APPS，然后 makemigrations
```

前端依赖管理：

```bash
cd frontend
npm install
npm add <package>
npm run build      # 产出 dist/
```

## 6. 常用命令

| 命令                                           | 说明                                                                    |
| ---------------------------------------------- | ----------------------------------------------------------------------- |
| `make up`                                      | 构建并启动 db + web                                                     |
| `make down`                                    | 停止并移除容器（保留本地数据与备份文件）                                |
| `make deploy`                                  | 生产部署 / 更新（调用 `deploy/deploy.sh`，可传 `ARGS="--skip-backup"`） |
| `make build`                                   | 只构建 web 镜像                                                         |
| `make ps` / `make logs`                        | 查看状态 / 跟踪日志                                                     |
| `make migrate`                                 | 容器内执行数据库迁移                                                    |
| `make makemigrations`                          | 生成迁移文件                                                            |
| `make shell`                                   | 容器内 Django shell                                                     |
| `make superuser`                               | 创建后台管理员                                                          |
| `make test`                                    | 后端测试（容器内）                                                      |
| `make test-e2e`                                | [多标签页账号切换回归](#104-多标签页账号切换回归)（本机浏览器和临时测试库） |
| `make lint` / `make format`                    | ruff + mypy + 前端类型检查 / 格式化                                     |
| `make backup`                                  | `pg_dump` 到备份目录（自动清理过期备份）                                |
| `make backup-list`                             | 列出备份文件                                                            |
| `make restore FILE=fund_pooling-xxx.dump`      | 从备份恢复                                                              |
| `make info`                                    | 查看本地数据目录与备份目录占用                                          |
| `make dev-db` / `dev-backend` / `dev-frontend` | 本地开发三件套                                                          |

## 7. 环境变量

见 [.env.example](.env.example)，关键项：

| 变量                                    | 默认                  | 说明                                                                |
| --------------------------------------- | --------------------- | ------------------------------------------------------------------- |
| `DJANGO_SECRET_KEY`                     | —                     | 生产必须更换，随机长字符串                                          |
| `DJANGO_DEBUG`                          | `true`                | 本地开发用；compose 内固定为 `false`                                |
| `DJANGO_ALLOWED_HOSTS`                  | `localhost,127.0.0.1` | 生产填域名，逗号分隔                                                |
| `API_DOCS_ENABLED`                      | 同 `DJANGO_DEBUG`     | 是否注册 `/api/docs/` 等文档路由                                    |
| `CSRF_TRUSTED_ORIGINS`                  | —                     | HTTPS 域名，如 `https://example.com`                                |
| `POSTGRES_DB/USER/PASSWORD`             | `fund_pooling`        | 容器初始化时创建                                                    |
| `POSTGRES_PORT_HOST`                    | `5432`                | 映射到宿主机（仅 127.0.0.1）                                        |
| `PGDATA_HOST_PATH`                      | —                     | 数据库数据目录（本地磁盘绝对路径）                                  |
| `BACKUP_HOST_PATH`                      | —                     | `pg_dump` 备份输出目录（宿主机路径，仅 `make backup/restore` 使用） |
| `BACKUP_KEEP_DAYS`                      | `14`                  | 备份保留天数                                                        |
| `WEB_PORT`                              | `8000`                | 前端/接口对外端口                                                   |
| `APP_VERSION`                           | `0.1.0`               | 同时作为 web 镜像 tag                                               |
| `GUNICORN_WORKERS` / `GUNICORN_THREADS` | CPU×2+1 / 2           | Gunicorn 调优                                                       |

密钥生成：

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(50))"
```

## 8. 镜像构建与镜像管理

`web` 镜像为三阶段构建（根目录 `Dockerfile`）——该镜像同时包含前端产物与后端服务，
所以 Dockerfile 放在仓库根目录，构建上下文也是根目录：

1. `node:22-alpine`：`npm ci` + `vite build`，构建时 `VITE_BASE=/static/`；
2. `python:3.13-slim-bookworm` + uv 官方镜像：`uv sync --frozen --no-dev`，依赖层可缓存；
3. `python:3.13-slim-bookworm`：拷贝虚拟环境与代码、把前端产物放进 `staticfiles/`、
   `collectstatic` 补齐 admin 静态文件，以非 root 用户 `app` 运行 Gunicorn。

常用镜像操作：

```bash
docker compose build                 # 构建 web 镜像并打 tag fund_pooling/web:0.1.0
docker compose images                # 查看镜像
docker compose push web              # 推送到镜像仓库（需 docker login）
docker compose pull                  # 拉取镜像
docker compose up -d --build         # 构建 + 启动
docker compose up -d --force-recreate web   # 仅重建 web
```

## 9. 生产部署

完整步骤（含局域网 / 旧电脑自建 / Cloudflare Tunnel）、排错与安全清单见
**[deploy/DEPLOY.md](deploy/DEPLOY.md)**，这里是速览：

1. 服务器准备 Docker（Compose ≥ 2.24）；`database/` 由 deploy.sh 自动创建，Linux 上会自动修正属主（否则给出 chown 命令）；
2. 配置 `.env`：`DJANGO_SECRET_KEY`、`POSTGRES_PASSWORD`、`DJANGO_ALLOWED_HOSTS=<域名>,127.0.0.1`、
   `CSRF_TRUSTED_ORIGINS=https://<域名>`，`PGDATA_HOST_PATH` / `BACKUP_HOST_PATH` 指向服务器本地目录；
3. 部署：`make deploy`（首次部署会自动跳过备份），自动备份 → 构建/拉取 → 启动 → 健康检查；
4. 宿主机前置 Caddy 处理 HTTPS，转发到 `127.0.0.1:8000`（模板见 `deploy/Caddyfile`）；
5. 生产编排用 `deploy/docker-compose.prod.yml` 叠加：只监听 127.0.0.1、不暴露 5432、资源限额、Gunicorn 3 worker。

```bash
# 部署 / 更新
make deploy
# 生产环境手动操作
docker compose -f docker-compose.yml -f deploy/docker-compose.prod.yml ps
```

> **只验证生产编排、不发布**：
> `docker compose -f docker-compose.yml -f deploy/docker-compose.prod.yml up -d --build`。
> 它不做部署前备份，也不做健康检查，仅用于本地确认 127.0.0.1 绑定、资源限额、
> `DJANGO_SECURE_COOKIES=true` 等行为是否生效。
> 正式发布请始终用 `make deploy`。

### 预置目录与个人渠道

在「设置 → 渠道管理 → 添加渠道」选择系统预置平台，或填写自定义的私有名称和类型。
管理员可在 Django Admin 的「渠道管理 → 预置渠道」维护公共平台。每人可以为同一平台设置自己的别名，
留空时跟随平台名称。已添加的平台归档后可直接恢复。

| 模型 | 表 | 职责 |
|---|---|---|
| `Channel` | `channels_channel` | 存储共享平台的名称和类型。初始目录包含 31 个平台 |
| `UserChannel` | `channels_userchannel` | 存储个人配置。预置渠道引用平台并可设别名，私有渠道直接存储名称和类型 |

交易、定投、持仓分组和筛选都使用个人渠道 ID。清空账本仅移除自己的渠道配置，不影响公共目录或其他用户。

### 渠道初始化与恢复

`channels.0001_initial` 一次创建预置目录和个人渠道表，并按 [首版名单](backend/channels/presets/v1.py) 的顺序写入
31 个平台。交易和定投建表时直接引用个人渠道。

`migrate` 和 `flush` 结束后，仅当预置目录表存在且为空时才会重新填充。只要目录仍有记录，
后台的改名、删除和新增都会保留。**不要用 `flush` 修复目录，它会清空整个数据库的业务数据。**
如需调整随版本发布的预置平台，保留原版本名单，新增版本和数据迁移，并让空目录恢复使用新版本。

### 共享市场数据

所有账本共用 `market_data` 中的资产、产品公告、价格、汇率与休市日期记录。已登录用户在
`/api/market-data/` 搜索资产和维护手工报价。个人资产详情由 `/api/portfolio/` 提供。
清空单个账本会保留共享行情。Django Admin 可维护资产和公告，价格与汇率仅供核查。

### 持仓与收益分析

[持仓](docs/portfolio/portfolio-design.md)按交易记录估值。总览、持仓和资产详情共用同一套计算，日结按结算时点使用相同的估值规则。

[收益分析](docs/analytics/analytics-design.md)提供总览和单项资产的年化计算。打开 `/analysis` 可查看已结算的累计收益走势和月度收益。
`GET /api/analytics/performance/` 支持 `range=month|quarter|year|all`，分别对应近 30、90、365 天及全部历史，默认全部。
缺少价格、汇率或收益基准时保留缺口。补录或更正历史交易后，持仓随流水更新，后台从最早受影响日逐日补齐和重算快照，包含周末和节假日。已有交易即使不再修改，系统也会定期检查并补齐漏掉的日结。

### 账本数据管理

[账本数据管理](docs/data-management/data-management-design.md)在设置页提供清空前预览和清空操作，分别调用
`GET /api/data-management/stats/` 和 `POST /api/data-management/clear/`。清空只影响当前账本，保留账号、偏好、预置平台和共享行情。
提交清空请求时，`user_id` 必须与预览和登录账号一致，`confirm_text` 必须逐字填写「确认删除」。
交易流水导出和区间重算分别由交易与快照应用提供。导出的 CSV 不能用于完整恢复账本。

开发时可在 `backend/` 执行 `uv run python manage.py seed_demo_holdings --username <测试账号>`。
重跑保留现有流水，加 `--reset` 仅重建这条命令创建的交易并重算当天快照。交易变化也会触发已有历史快照更新。已有个人初始持仓冲突时整次回滚。

### 交易、定投与快照

[交易](docs/transactions/transactions-design.md)通过 `/api/transactions/` 管理录入、确认、修改、转移、撤销与恢复。`/api/transactions/export/` 导出全量流水。前端继续使用 `/transactions` 页面。持仓估值和日结都以同一套份额与成本重放结果为准。

场外申购确认时记录实际含费金额，场外赎回每次成交都保留回单和净款。转出、转入按等量负份额和正份额成对提交。
约束直接写入[初始迁移](docs/transactions/transactions-implement.md)。其他已登记同名旧迁移的开发环境请使用空 PostgreSQL 库初始化。

[定投](docs/sips/sips-design.md)通过 `/api/sips/` 管理计划。`generate_sip_orders` 自动扣款和手工补记都创建交易，按实际确认金额和份额更新进度。

[快照](docs/snapshots/snapshots-design.md)通过 `/api/snapshots/` 读取每日结果，设置页通过
`/api/snapshots/recalculate/` 补齐指定区间的缺失日期或手动修复。历史交易提交后，系统自动补算到最近应完成日结的日期，关闭网页也会继续。
首日缺少前一天的快照时，系统按真实账本补建基准。仅作期初基准的记录不计入收益走势。
Web 容器启动时及每小时第 5 分钟执行 `detect_snapshot_gaps`。它从各账本首笔有效流水检查到最近应完成的日结，把最早缺口合并到该账本的重算任务。没有有效流水的账本跳过检查。
容器每分钟执行 `rebuild_snapshots` 处理新登记和中断的任务。`GET /api/snapshots/rebuild-status/` 提供当前账号的进度和失败提示。已失败的任务可在设置页重试。
`settle_snapshot --sync` 在上海时间每天 23:50 执行日结。自动补算或手动重算历史快照发现缺少净值、收盘价或估值汇率时，后台会立即按已开启的数据源补取，并更新相关持仓估值、日收益和月度汇总。行情未披露或来源暂时失败时，保留缺口，在下次同步时重试。详见[补算后的行情回补](docs/snapshots/snapshots-implement.md#补算后的行情回补)。
前端按应用直接引用 `api/transactions.ts`、`api/sips.ts`、`api/snapshots.ts` 和各自的类型文件。

### 账号偏好和行情同步

[用户偏好](docs/preferences/preferences-design.md)通过 `/api/preferences/` 读取和部分更新。主题、涨跌配色和两个行情同步开关随账号保存。登录同一账号的其他设备在打开页面或切回窗口时读取最新值。

[行情同步](docs/quote-sync/quote-sync-design.md)按持有区间、美元定投和快照缺口补齐价格与汇率。设置页通过 `POST /api/quote-sync/` 发起同步，通过 `GET /api/quote-sync/status/` 读取最近的成功时间和失败项。日结命令 `settle_snapshot --sync` 复用同一流程。

清空账本会删除本人的同步记录，保留账号偏好和共享行情。详见[同步接口与验证](docs/quote-sync/quote-sync-implement.md)。

### 开发库初始化

当前版本以空 PostgreSQL 数据库为起点。在 `backend/` 运行 `uv run python manage.py migrate` 或启动 Web 容器。
下列七个业务应用共创建 22 张表，另有账号与 Django 自带应用的表。`portfolio`、`analytics` 和 `data_management` 均无独立数据表。

| 应用 | 表数 | 建表依赖 |
|---|---:|---|
| `preferences` | 1 | 仅引用用户，独立于账本和共享市场数据 |
| `channels` | 2 | 用户，含预置平台初始化 |
| `market_data` | 5 | 共享市场数据独立安装 |
| `sips` | 5 | 先建计划、排期和缺汇率记录。交易表就绪后再建扣款名额和对账记录 |
| `transactions` | 4 | 交易引用用户、个人渠道、资产和定投计划。状态变更、赎回回单和余量结案关联原交易 |
| `quote_sync` | 1 | 行情同步状态只引用用户 |
| `snapshots` | 4 | 每日快照、价格依赖、汇率依赖和重算任务，仅依赖用户和共享市场数据 |

`sips.0001_initial` → `transactions.0001_initial` → `sips.0002_deduction_history` 的顺序让计划和交易之间的双向引用都有数据库外键约束。完整初始化请执行全部迁移。
旧开发库应重建或切换到空库，直接跳过同名迁移会留下不一致的表结构。详见[初始化和验证](docs/market-data/market-data-implement.md)。

## 10. 测试与检查

### 10.1 工具链职责

`make lint` 运行前三项。单元测试和浏览器回归可以分别执行。

| 工具                            | 负责                                                                                                                               | 入口                        |
| ------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------- | --------------------------- |
| **ruff**                        | 代码风格、导入排序、未使用导入/变量、未定义名，以及 B / PL 系列的部分逻辑缺陷                                                      | `make lint`、`make format`  |
| **mypy**（+ django-stubs 插件） | **类型正确性唯一权威**：参数与返回值、泛型参数、`None` 收窄，以及 Django ORM / Admin / 表单的动态成员（`objects`、外键、反向关系） | `make lint`、编辑器内联提示 |
| **vue-tsc**                     | 前端 TypeScript 类型检查                                                                                                           | `make lint`                 |
| **Django test**                 | 运行时行为（鉴权、限流、CSRF、社交登录、邮箱约束）                                                                                 | `make test`                 |
| **Node test**                   | 前端请求、组件与状态管理                                                                                                            | 在 `frontend/` 运行 `npm test` |
| **Playwright + Django**         | 真实浏览器多标签页共享会话、账号切换、读写与退出                                                                                    | `make test-e2e`             |

编辑器侧的分工：

| 工具                          | 负责                                              | 关键配置                                                              |
| ----------------------------- | ------------------------------------------------- | --------------------------------------------------------------------- |
| **Pylance**                   | 补全、跳转、重命名、自动 import；**不做类型检查** | `.vscode/settings.json` 的 `python.analysis.typeCheckingMode = "off"` |
| **Mypy Type Checker**（扩展） | 内联类型提示，结论与 `make lint` 完全一致         | 从 `backend/` 运行，读 `backend/pyproject.toml`                       |

> **为什么不让 Pylance 做类型检查？**
> 它不执行 mypy 的 django-stubs 插件，而 Django 的大量成员由元类在运行时注入。
> Pylance 只能把它们当作「不存在的属性」，于是持续误报；要消除误报，要么全局关掉
> `reportAttributeAccessIssue`（等于放弃它最有用的那条检查），要么到处写
> 忽略注释。两种代价都不划算——类型正确性交给真正理解 Django 的 mypy。

### 10.2 常用命令

```bash
make test                    # Django 测试（容器内，需 db 运行）
make test-e2e                # 多标签页账号切换（本机，需 PostgreSQL 和浏览器）
make lint                    # ruff + mypy + 前端 vue-tsc
make format                  # ruff format

# 等价的直接调用
cd backend && uv run ruff check . && uv run mypy .
cd frontend && npm run type-check
```

### 10.3 报错该不该修

出现报错时先看来源，处理方式不同：

| 来源                             | 处理                               |
| -------------------------------- | ---------------------------------- |
| ruff                             | 必须修——`make lint` 会红           |
| mypy（编辑器内联或 `make lint`） | 必须修——这是类型问题的唯一权威结论 |
| Pylance 的补全建议 / 导入提示    | 参考即可，不影响门禁               |

新增代码的最低要求：**`make lint` 与 `make test` 都通过**。

### 10.4 多标签页账号切换回归

在仓库根目录运行 `make test-e2e`。本机需要 uv、Node.js 22.12 或更高版本、npm 和可创建测试库的 PostgreSQL 账号。使用项目默认配置时，首次准备可执行以下命令。

```bash
make dev-db
npm --prefix frontend ci
# 已有 Google Chrome 时可跳过下一行
(cd frontend && npm exec -- playwright-core install chromium)
make test-e2e
```

[Django 测试](backend/accounts/tests/browser.py)构建临时前端，使用独立的 PostgreSQL 测试库和本机随机端口。每个场景重新创建两个账号。[浏览器脚本](frontend/tests/e2e/session-tabs.mjs)优先使用 Playwright 安装的 Chromium，找不到时使用本机 Google Chrome。无需启动 Web 容器或 Vite，也无需提供个人账号。运行结束后，测试框架会清理临时构建和测试库。

| 场景 | 通过条件 |
|---|---|
| 通知正常 | 甲退出后，十个旧标签页在乙登录前主动复核并隐藏账本，无需点击 |
| 浏览器不支持通知 | 禁用 `BroadcastChannel` 后，旧页读取、写入、导出、清空、重算和退出都被拒绝 |
| 消息丢失 | 通道仍可创建，但消息未送达。旧请求仍带甲的编号，服务端返回 `403 session_user_changed` |
| 页面启动中切换账号 | 暂停入口脚本，直接登录乙。已打开的甲页面收到登录通知，启动中的页面仍以甲的编号核对会话 |

测试还会验证乙可以正常增删渠道和退出，检查原渠道、偏好及快照状态。为方便在无浏览器环境运行单元测试，`make test` 和前端 `npm test` 均不包含此项。

## 11. 常见问题

- **端口占用**：修改 `.env` 的 `WEB_PORT` / `POSTGRES_PORT_HOST`。
- **web 反复重启**：`make logs web` 查看，多为数据库未就绪或密码不一致；
  entrypoint 会等待数据库并在失败时退出。
- **前端 503「前端尚未构建」**：说明直接跑了 Django 而没构建镜像，
  用 `make up`，开发时访问 Vite（5173）。
- **备份文件在哪**：`make info` / `make backup-list` 会直接打印 `BACKUP_HOST_PATH`
  的实际取值；保留天数由 `BACKUP_KEEP_DAYS` 控制。
- **路径含空格**：`BACKUP_HOST_PATH` 路径含空格时必须在 `.env` 中加引号。
- **Docker Desktop 文件共享**：需包含 `/Users`（默认包含），否则本地 `database/` 无法挂载。
- **构建报 `failed to update builder last activity time ... operation not permitted`**：
  BuildKit 无法写入 `~/.docker/buildx/activity`。把 buildx 配置目录指到可写位置即可：
  `BUILDX_CONFIG=$(mktemp -d) docker compose build`。不要用 `DOCKER_BUILDKIT=0` 绕过——
  Dockerfile 使用了 `RUN --mount`，旧构建器不支持。
- **首次启动较慢**：`db` 健康检查 `start_period` 60s，`web` 需等 `db` healthy。
- **局域网 / 其他设备访问**：把访问地址的 IP 或域名加入 `.env` 的
  `DJANGO_ALLOWED_HOSTS`（如 `localhost,127.0.0.1,192.168.1.10`）。
- **`auth_*` / `django_*` 表为什么和业务表同库？**：这是 Django 的标准形态，
  **不建议拆成独立的 user/auth 库**——跨库外键不被支持（业务模型
  `ForeignKey(AUTH_USER_MODEL)` 会失效）、`transaction.atomic()` 无法跨库，
  且 Admin / Session / ContentType 都依赖 `auth_user` 在同一库；
  而这些表体积很小（约 440 KB，全库 8.6 MB）。要扩展用户字段时，加
  `UserProfile`（OneToOne）或自定义 `AUTH_USER_MODEL`；要多系统统一登录时，
  拆的是**认证服务**（OIDC / Keycloak），而不是数据库。
- **忘记密码 / 新增登录账号**：`docker compose exec web python manage.py changepassword <用户名>`；
  新增账号 `make superuser`（或在 Admin 的用户管理里创建）。
- **可以用邮箱登录吗**：可以，登录页输入用户名或邮箱都行（邮箱不区分大小写）。
  邮箱需在 Admin 用户资料或 `create_user(..., email=...)` 中填写；若同一邮箱对应多个账号，
  登录会被拒绝，请改用用户名。
- **如何进入数据库**：`docker compose exec db psql -U fund_pooling -d fund_pooling`。

## License

MIT

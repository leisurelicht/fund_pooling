# 本地开发与测试

本地开发用 Docker 运行 PostgreSQL，Django 和 Vite 在宿主机上热更新。
若只想运行完整应用，按 [README 的快速开始](../../README.md#快速开始)启动即可。

## 首次配置

准备 Docker Compose、Make、uv、Python 3.13、Node.js 22.12 或更高版本及 npm。
在仓库根目录按[环境配置](../../README.md#1-配置环境)准备 `.env`。若已通过 `make up`
启动完整应用，先执行 `make down`，避免 Web 容器占用 Django 的端口。

```bash
make dev-db
make ps
npm --prefix frontend ci
(cd backend && uv sync)
```

等 `db` 显示 `healthy` 后，执行迁移。已有账号可跳过创建管理员这一步。
创建账号时需填写唯一的邮箱。

```bash
(cd backend && uv run python manage.py migrate)
(cd backend && uv run python manage.py createsuperuser)
```

新开发库从空 PostgreSQL 数据库初始化。旧库若已登记同名迁移却有不同表结构，
请保留原库并切换到空库，见[迁移依赖与验证](../market-data/market-data-implement.md#空库初始化)。
需要样例时可在隔离的开发库中[生成演示持仓](../data-management/data-management-implement.md#演示持仓)。

## 启动与调试

数据库运行后，在两个终端分别执行 `make dev-backend` 和 `make dev-frontend`。
打开 [Vite 页面](http://localhost:5173/)。Vite 默认将 `/api`、`/admin` 和 `/static`
转发至 `http://127.0.0.1:8000`，可用 `VITE_PROXY_TARGET` 调整[代理目标](../../frontend/vite.config.ts)。

Django 读取仓库根目录的 `.env`。`API_DOCS_ENABLED` 默认跟随 `DJANGO_DEBUG`，
本地调试时可打开 [Swagger UI](http://localhost:8000/api/docs/)、
[Redoc](http://localhost:8000/api/redoc/) 或 [OpenAPI Schema](http://localhost:8000/api/schema/)。
Compose 将 `DJANGO_DEBUG` 固定为 `false`，默认关闭这些页面。
自行调用受保护的 API 时，先看[会话与请求头](../accounts/accounts-auth-implement.md#直接调用接口)。

本地开发服务器不会运行 [Web 容器的定时任务](../../docker/crontab)。
验证后台行为时，按[定投调度](../sips/sips-implement.md#扣款调度)和
[日结与历史补算](../snapshots/snapshots-implement.md#接口与调度)手动执行对应命令。

## 代码与实施记录

- 从 [Django 路由](../../backend/config/urls.py)查找各业务接口，从
  [Vue 路由](../../frontend/src/router/index.ts)查找页面和登录守卫。
- 容器的构建过程见 [Dockerfile](../../Dockerfile)。[启动脚本](../../docker/entrypoint.sh)
  等待数据库就绪、执行迁移并启动服务。前端构建产物和 Django 后台共用 `/static/`。
- [页面框架与路由](../fund-holdings/implement/01-page-frame.md)记录初版方案。
  总览、资产详情和移动端等页面的验证结果见[实施与验收记录](../fund-holdings/implement/PROGRESS.md)。
- 预置平台缺失时，先核对[渠道目录的初始化与恢复规则](../fund-holdings/implement/02-models.md#步-5channel-与-userchannel)。

## 测试与检查

在仓库根目录运行以下命令。提交代码前运行 `make lint` 和后端测试。
后端测试需要可创建测试库的 PostgreSQL 账号。

| 验证内容 | 命令 | 运行条件 |
| --- | --- | --- |
| 后端静态检查和前端类型检查 | `make lint` | 本机已安装前后端依赖 |
| 后端测试，本地源码 | `(cd backend && uv run python manage.py test)` | 数据库已启动 |
| 后端测试，容器镜像 | `make test` | Web 容器已运行且镜像包含本次改动 |
| 持仓、详情及收益分析接口基准 | `make benchmark-api` | 数据库已启动，单独运行 |
| 前端测试 | `npm --prefix frontend test` | 本机已安装前端依赖 |
| 前端生产构建 | `npm --prefix frontend run build` | 构建结果位于 `frontend/dist/` |
| [多标签页账号切换](../accounts/accounts-auth-implement.md#多标签页账号切换回归) | `make test-e2e` | 需要本机浏览器，单独运行 |

`make lint` 依次运行 Ruff、mypy 和 vue-tsc。mypy 通过 django-stubs 识别 Django ORM 的动态属性。
仓库的 [VS Code 配置](../../.vscode/settings.json)将类型检查交给 mypy，Pylance 负责补全和跳转。

### 接口性能对照

`make benchmark-api` 用临时 PostgreSQL 测试库构造三组账本。小账本有 100 笔申购、5 项资产和一年历史。
两组大账本均有 1,000 笔交易、20 项资产和三年历史，其中一组把 100 笔申购换成有成交回执的赎回。
每组有三个渠道，一半交易集中在详情页使用的美元资产上。收益分析使用独立生成的日结序列，包含缺日和缺价。

[基准脚本](../../backend/portfolio/benchmarks.py)通过已登录的 Django 测试客户端请求各接口。每个接口预热一次，随后采样七轮，每轮反转接口访问顺序。
输出每个接口的耗时中位数、SQL 执行次数和响应正文的 SHA-256。计时包含会话和账号核验、数据库读取、业务计算与 JSON 输出，排除造数、网络和浏览器渲染。
比较两个版本时使用同一脚本、依赖和数据库配置，交替运行，先核对对应响应摘要，再比较耗时。耗时受机器负载影响，不设固定的毫秒阈值。

以 `40668ce` 为基线，使用本机 PostgreSQL 17 和含 100 笔赎回的大账本，各版本独立运行三次，再取三次中位数的中位数。三组账本共 27 组响应的摘要均一致。

| 接口 | 基线耗时（毫秒） | 优化后耗时（毫秒） | SQL 次数变化 |
| --- | ---: | ---: | ---: |
| 总览 | 50.59 | 33.02 | 9 → 11 |
| 按资产列持仓 | 46.47 | 28.78 | 8 → 10 |
| 按渠道列持仓 | 48.26 | 29.22 | 8 → 10 |
| 资产详情 | 37.49 | 23.84 | 14 → 13 |
| 一个月净值曲线 | 2.53 | 2.07 | 4 → 4 |
| 全部净值曲线 | 12.74 | 3.43 | 4 → 4 |
| 近 30 天收益 | 3.27 | 2.73 | 3 → 3 |
| 近 365 天收益 | 7.19 | 4.27 | 3 → 3 |
| 全部收益 | 15.72 | 7.44 | 3 → 3 |

## 常见问题

| 现象 | 处理方法 |
| --- | --- |
| Web 端口冲突 | 修改 `.env` 中的 `WEB_PORT` 调整容器端口映射 |
| 数据库端口冲突 | 将 `POSTGRES_PORT_HOST` 和本地 Django 的 `POSTGRES_PORT` 改为同一可用端口 |
| 访问 Django 首页提示「前端尚未构建」 | 热更新模式从 5173 端口进入。完整容器模式用 `make up` 构建并启动 |
| Web 容器反复重启 | 用 `docker compose logs --tail=100 db web` 查看数据库就绪、连接密码和迁移错误 |
| Docker Desktop 无法挂载数据目录 | 检查文件共享设置是否允许访问 `PGDATA_HOST_PATH` 指向的目录 |

若 BuildKit 无法写入 `~/.docker/buildx/activity`，可以临时指定可写目录，
保留镜像构建所需的缓存挂载。

```bash
BUILDX_CONFIG=$(mktemp -d) docker compose build
```

生产环境的网络、反向代理和健康检查问题见[部署排错](../../deploy/DEPLOY.md#12-排错)。

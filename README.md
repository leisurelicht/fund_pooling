# Fund Pooling · 基金管理平台

Fund Pooling 是一个可自托管的个人基金账本，方便你集中管理不同银行、券商和基金平台的持仓。
每个账号独立记账，共用基金资料、价格和汇率。

- **交易**　记录初始持仓、申购、赎回、分红和渠道间转移，导出交易流水。
- **定投**　安排扣款计划，核对实际扣款、成交份额和执行进度。
- **持仓与收益**　查看持仓市值、累计收益走势和月度收益。补录历史交易后，系统自动重算受影响的快照。

后端使用 Django 6.1 和 Django REST framework，前端使用 Vue 3、TypeScript 和 Vite。
Docker Compose 运行 Web 服务和 PostgreSQL 17 两个容器。

## 快速开始

启动 Docker，确认已安装 Docker Compose 和 Make。以下命令均在仓库根目录执行。

### 1. 配置环境

```bash
make env
```

该命令从 [.env.example](.env.example) 生成 `.env`，已有文件会保留。首次运行请修改以下四项。

| 变量 | 填写内容 |
| --- | --- |
| `DJANGO_SECRET_KEY` | 至少 32 个字符的随机密钥，生成示例见模板 |
| `POSTGRES_PASSWORD` | 数据库密码，替换模板中的占位值 |
| `PGDATA_HOST_PATH` | 本地磁盘上的数据目录绝对路径，例如仓库下的 `database` 目录 |
| `BACKUP_HOST_PATH` | 宿主机上单独的备份目录绝对路径 |

### 2. 启动服务并创建账号

```bash
make up
make ps
```

Web 容器会自动执行数据库迁移。等 `db` 和 `web` 都显示 `healthy` 后，创建首个管理员账号。
按提示填写用户名、邮箱和密码。邮箱必填，且不能与其他账号重复。

```bash
make superuser
```

### 3. 记录第一笔交易

1. 用刚创建的用户名或邮箱[登录](http://localhost:8000/login)，在「设置 → 渠道管理」添加购买渠道。
2. 点击「记一笔」，选择交易类型。已有持仓可选「初始持仓（建仓）」。
3. 搜索基金代码或名称。找不到时可点「新建资产」，再填写交易信息并保存。

[持仓总览](http://localhost:8000/) · [管理后台](http://localhost:8000/admin/) · [健康检查](http://localhost:8000/api/core/health/)

## 本地开发

热更新模式只用 Docker 运行数据库，Django 和 Vite 在本机运行。
从容器模式切换时，先执行 `make down` 释放端口。
首次开发请按[开发指南](docs/development/development-implement.md)安装依赖并初始化数据库。

```bash
make dev-db
make dev-backend    # 终端一
make dev-frontend   # 终端二
```

打开 [Vite 开发页面](http://localhost:5173/)。Vite 会把 API 和管理后台请求转发到本地 Django。

## 常用命令

| 命令 | 用途 |
| --- | --- |
| `make ps` / `make logs` | 查看容器状态或跟踪日志 |
| `make reload` | 容器模式下应用 `.env` 更改，无需重新构建镜像 |
| `make down` | 停止并移除容器，保留数据和备份 |
| `make lint` | 运行 Ruff、mypy 和前端类型检查 |
| `make test` | 在运行中的 Web 容器内执行后端测试 |
| `npm --prefix frontend test` | 在本机运行前端测试 |
| `make test-e2e` | 验证[多标签页账号切换](docs/accounts/accounts-auth-implement.md#多标签页账号切换回归) |

运行 `make help` 查看 [Makefile](Makefile) 提供的全部命令。测试环境要求见[测试与检查](docs/development/development-implement.md#测试与检查)。

## 数据与备份

PostgreSQL 将数据写入 `PGDATA_HOST_PATH` 下的 `pgdata/`。
`make backup` 将整个数据库备份到 `BACKUP_HOST_PATH`，用 `make backup-list` 查看备份。
**交易 CSV 只包含流水，无法恢复完整账本。**

详见[数据目录迁移与恢复注意事项](docs/data-management/data-management-implement.md)。
生产环境使用 `make deploy` 部署或更新，配置与回滚步骤见[生产部署指南](deploy/DEPLOY.md)。

## 文档导航

| 主题 | 文档 |
| --- | --- |
| 系统设计 | [功能设计](docs/fund-holdings/fund-holdings-design.md) · [架构与接口](docs/fund-holdings/fund-holdings-arch-design.md) · [空库初始化](docs/market-data/market-data-implement.md#空库初始化) |
| 账号与设置 | [登录与会话](docs/accounts/accounts-auth-design.md) · [用户偏好](docs/preferences/preferences-design.md) · [渠道管理](docs/fund-holdings/implement/07-settings.md#步-1渠道列表与新建接口) |
| 记账 | [交易](docs/transactions/transactions-design.md) · [定投](docs/sips/sips-design.md) · [定投配额](docs/sips/sips-quota-design.md) · [账本数据管理](docs/data-management/data-management-design.md) |
| 行情 | [市场数据](docs/market-data/market-data-design.md) · [价格与汇率同步](docs/quote-sync/quote-sync-design.md) |
| 估值与收益 | [持仓估值](docs/portfolio/portfolio-design.md) · [每日快照](docs/snapshots/snapshots-design.md) · [历史重算](docs/snapshots/snapshots-implement.md#自动重算与恢复) · [收益分析](docs/analytics/analytics-design.md) |

## 许可证

[MIT](LICENSE)

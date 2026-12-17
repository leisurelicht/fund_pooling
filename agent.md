# fund_pooling — Agent 指南

Django 6.1 + DRF + Vue 3 + Vite 8 + TypeScript + PostgreSQL 17 全栈项目。
uv 管理 Python 依赖，Docker Compose 编排 `postgres:17-alpine` + 自建 web 镜像。

## 架构

- **同容器同端口**：前端产物打进 `staticfiles/`，Django 以 `/static/` 提供，Gunicorn 统一服务
- **路由**：`/api/*` → DRF    `/admin/*` → Django Admin    其余 → Vue SPA 兜底
- **鉴权**：Django Session + `EmailOrUsernameBackend`（用户名或邮箱登录，邮箱大小写不敏感）
- **CSRF**：登录页自动下发 csrftoken，`client.ts` 统一封装自动带 `X-CSRFToken`
- **Docker 构建**：三阶段 — node 构建前端 → uv sync 装 Python 依赖 → slim 运行时

## 目录约定

```
fund_pooling/
├── backend/
│   ├── config/          # settings / urls / wsgi / asgi
│   ├── core/            # 核心 app（健康检查、系统信息、SPA 入口；无模型、无迁移）
│   ├── accounts/        # 账号域（登录会话、第三方绑定、邮箱约束、用户档案）
│   ├── preferences/     # 账号偏好（主题、涨跌配色、价格与汇率同步开关）
│   ├── channels/        # 预置目录 Channel 与用户渠道 UserChannel（交易和定投关联后者）
│   ├── market_data/     # 全局资产、产品规则、交易日历、价格与汇率、行情来源
│   ├── sips/            # 定投计划、排期、扣款及对账
│   ├── snapshots/       # 日结、收益、快照重算与行情回补
│   ├── transactions/    # 交易、状态历史、赎回、份额与成本重放、导出
│   ├── quote_sync/      # 行情同步任务、价格与汇率需求、按用户记录同步状态
│   ├── portfolio/       # 持有区间、持仓估值、总览与个人资产详情
│   ├── analytics/       # 年化收益、已日结的累计收益走势与月度汇总
│   ├── data_management/ # 账本统计、清空和演示数据命令
│   └── pyproject.toml   # uv 依赖 + ruff 规则
├── frontend/src/
│   ├── api/             # fetch 封装、CSRF、错误处理
│   ├── auth/            # 登录状态管理
│   ├── components/      # entry/ 全局记账、shared/ 共享组件及各页面组件
│   ├── composables/     # 表单、提交重试与页面状态
│   ├── stores/          # 跨页面共享的账号偏好、账本回执和刷新状态
│   ├── types/           # 接口类型
│   ├── utils/           # 日期、数字、十进制计算和请求 ID
│   ├── router/          # vue-router + 登录守卫
│   └── views/           # 页面组件
├── docker/              # entrypoint.sh、wait_for_db.py
├── database/pgdata/     # PG 数据（gitignore，绝不提交）
└── deploy/              # 部署脚本与配置
```

## 编码约定

### All

- 每次修改代码后运行 `make lint`，确保没有报错；提交前必须为绿。

### Python（Django）

- ruff 规则：`E, F, I, N, D1, UP, B, DJ, PL` — docstring 必备，命名 snake_case。
  `PL` 是 Pylint 规则集的 Ruff 移植，本项目用它替代 Pylint（不要再装 Pylint 扩展）
- 类型检查：`uv run mypy .` 必须零报错（django-stubs 插件已配置，ORM 的 `objects` 等
  动态成员无需手写类型）；新增第三方库要自带类型存根，否则会报缺存根
- Django 特例：`app_name`、`urlpatterns` 保持小写（加注释说明，不要加 `noqa`）
- 未使用参数：前缀 `_request`；但**覆写父类方法时必须沿用父类的参数名与类型注解**，
  否则 mypy 会报 `override` 错误
- 异常：数据库层用 `DatabaseError`，不裸 `except Exception`
- 测试：类按功能分组，`setUp` 创建共享数据
- 自定义认证后端：用 `self.user_can_authenticate(user)` 检查 `is_active`

### TypeScript（Vue）

- `<script setup lang="ts">`，组合式 API
- 状态管理：`auth/session.ts` 为 reactive 单例，无需 Pinia
- 路由：`public: true` meta 放行未登录页；登录守卫在 `beforeEach` 中调 `loadSession()`
- API：`client.ts` 统一封装，POST 自动带 `X-CSRFToken`，`credentials: 'same-origin'`

### Docker

- 两个容器：`postgres:17-alpine` + 自建 web 镜像（三阶段构建）
- `entrypoint.sh` 等数据库就绪后自动 migrate
- **改 `.env` 后用 `make reload`（重建容器、不重建镜像）**
- `docker compose -f docker-compose.yml -f deploy/docker-compose.prod.yml` 叠加生产覆盖

## 文档规范

### 目录与命名

文档按域分子目录，区分设计与实施两类：

```
docs/<domain>/
├── <domain>-design.md       # 设计文档：为什么这样设计、流程怎么走
└── <domain>-implement.md    # 实施文档：实现细节、踩坑记录、上线 checklist
```

- 文件名后缀 `-design` 表示设计文档，`-implement` 表示实施文档
- 一个域至少有一篇设计文档；实施文档按需创建，不做硬性要求

### 设计文档

**只写核心思路、设计与实施流程，不写代码。** 源码是实现的唯一事实来源，文档写「为什么这样设计」
和「流程怎么走」。

具体规则：

- **不出现代码块**：不贴 Python / TypeScript / SQL / shell / 配置样例
- **不出现实现级参数**：像素值、字段长度、阈值、组件名、函数名等细节一律不写
- **路径只写到模块级**：说「accounts 的登录流程」，而不是逐文件列路径清单
- **每处设计必须给出「为什么」**：只写结论的文档无法判断日后能否改动
- **用表格与编号列表承载结构**：职责划分、接口清单、失败分支、决策对照、配置项
- **必须覆盖的章节**：目标、架构与职责划分、设计决策及理由、流程步骤、边界与失败情况、
  外部依赖与配置、测试覆盖、迁移策略、未来扩展、修订记录
- **如实记录缺口**：错误提示或文案里提到但尚未实现的入口，必须写进「未来扩展」，
  不能让文档许诺不存在的能力

### 修订记录

设计文档末尾维护版本表，每次实质修改追加一行，写明「改了什么」与「为什么改」。
不要直接覆盖历史结论——保留演进过程，便于回溯当初的取舍。

## 日常任务

- **新增接口**时在对应 app 的 `urls.py` 注册路由。账号和系统接口分别放在 `accounts` 和 `core`。
  DRF 全局默认要求登录，公开接口需显式声明权限。
- **交易**使用 `/api/transactions/`，前端直接导入 `api/transactions.ts` 和 `types/transactions.ts`。
  份额、成本和在途由 `transactions/domain/` 重放，持仓估值和快照共用同一结果。
  建表顺序为定投计划、交易、定投扣款名额与对账记录。
- **账号偏好**使用 `/api/preferences/`，前端通过 `stores/preferences.ts` 共用当前账号的偏好。
  清空账本应当保留账号偏好，删除当前用户的同步记录。
- **行情同步**使用 `POST /api/quote-sync/` 和 `GET /api/quote-sync/status/`，前端直接使用
  `api/quoteSync.ts` 和 `types/quoteSync.ts`。`quote_sync` 汇总持有区间、定投备汇日期和快照缺口，
  手动同步与 `settle_snapshot --sync` 共用 `quote_sync.services.sync_quotes`。
- **市场数据**的接口统一放在 `/api/market-data/`，前端使用 `api/marketData.ts` 和 `types/marketData.ts`。
  行情写入和删除通过 `market_data.services.quotes` 处理。
  `snapshots` 订阅行情变更，在同一事务内修复受影响的快照。共享行情模块保持独立，避免反向导入个人账本。
- **定投与快照**分别使用 `/api/sips/` 和 `/api/snapshots/`，前端从 `api/sips.ts`、`api/snapshots.ts`
  以及同名 `types/` 模块直接导入。交易确认和撤销通过交易接口处理，日结与扣款调度命令由各自应用维护。
- **持仓**在 `portfolio/domain/` 计算持有区间与估值。交易持仓选项、行情同步和日结仅复用领域计算。
  页面查询在 `portfolio/services/` 组合账本、当日涨跌和年化，接口层负责身份、分页和序列化。
  前端持仓、总览和资产详情从 `api/portfolio.ts` 和 `types/portfolio.ts` 导入。
- **收益分析**的 `analytics.returns` 只处理现金流与期末价值。历史分析通过 `snapshots.history` 读取已结算快照。
  分析页使用 `GET /api/analytics/performance/`，前端从 `api/analytics.ts` 和 `types/analytics.ts` 导入。
- **账本数据管理**使用 `/api/data-management/`，前端从 `api/dataManagement.ts` 和 `types/dataManagement.ts` 导入。
  清空预览与实际回执共用范围。新增个人数据表时核对关联记录、删除顺序、清空计数和账号隔离。
  交易导出和快照重算由各自应用提供。
- **新增页面**：`views/` 下新建组件 → `router/index.ts` 加路由（需登录则不加 `meta: { public: true }`）
- **新增模型**：在对应 app 的 `models.py`（或 `models/` 包内按域分文件）定义 → `makemigrations` → `migrate` → 序列化器 + 视图 + 路由

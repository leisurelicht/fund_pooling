# 市场数据实施与验证

## 模块与入口

| 代码 | 责任 |
|---|---|
| `backend/market_data/models/` | `Asset`、`AssetRule`、`AssetPrice`、`FxRate`、`TradingHoliday` 及产品规则和汇率查询 |
| `backend/market_data/calendar.py`、`services/disclosure.py` | 开市日、时区、披露日期及缺口 |
| `backend/market_data/providers/` | 获取及校验基金净值、未复权收盘价和外汇参考价 |
| `backend/market_data/services/quotes.py` | 调用 `store_quotes`、`delete_manual_price`、`delete_manual_rate` 时先取得事务锁，统一检查来源和保存报价 |
| `backend/preferences/` | 管理每个账号的价格、汇率同步开关和外观 |
| `backend/portfolio/domain/exposure.py` | 提供按资产合并的持有区间 |
| `backend/quote_sync/services.py` | 汇总持仓、定投与快照需求并记录[同步结果](../quote-sync/quote-sync-implement.md) |
| `backend/sips/queries.py` | 返回美元定投的备汇日期及缺汇率的历史实扣日 |
| `backend/snapshots/quote_gaps.py` | 查询快照中仍待补齐的价格、汇率日期及估值依据 |
| `backend/snapshots/apps.py`、`backend/snapshots/rebuilds.py` | 订阅 `quotes_changed`，按历史行情引用合并各账本的重算请求，并在同一事务内修复暂估。详见[行情修正与删除](../snapshots/snapshots-implement.md#行情修正与删除) |
| `frontend/src/api/marketData.ts`、`frontend/src/types/marketData.ts` | 行情接口及类型。个人资产详情由持仓接口提供，同步任务使用 `api/quoteSync.ts`，开关由 `api/preferences.ts` 维护 |

价格与汇率在 Django Admin 中只读，手工写入从行情页面进入。新增来源或批量导入也应使用统一写入入口，避免直接更新报价而遗漏快照依赖。涉及账户锁的操作先取得市场数据锁，沿用日结和区间重算的加锁顺序。

## 接口

所有接口要求登录并携带 `X-User-Id`。市场数据不包含个人交易和持仓信息，但手工调整价格或汇率会影响快照。查询和修改都执行[页面账号校验](../accounts/accounts-auth-design.md#38-多标签页账号校验)。

| 路径 | 方法与用途 |
|---|---|
| `/api/market-data/assets/` | GET 搜索与分页，POST 新建资产。已有代码返回 409 |
| `/api/market-data/assets/{code}/prices/` | GET 曲线，POST 手工报价，DELETE 删除手工报价 |
| `/api/market-data/prices/?code=…` | 同上。包含斜杠、点段、空白或非 ASCII 字符时用查询参数传入精确代码 |
| `/api/market-data/price-list/?code=…` | GET 区间内各类报价，包含参考净值 |
| `/api/market-data/fx-rates/` | GET 汇率列表，POST 手工汇率，DELETE 删除手工汇率 |
| `/api/portfolio/assets/{code}/`、`/api/portfolio/asset-detail/?code=…` | GET 当前用户的资产详情 |
| `/api/preferences/` | GET 读取行情开关和外观，PATCH 部分更新。详见[用户偏好](../preferences/preferences-implement.md) |
| `/api/quote-sync/status/` | GET 读取最近成功时间与失败清单 |
| `/api/quote-sync/` | POST 按当前用户设置同步 |

两种价格查询都使用 `from`、`to`，曲线可选 `kind`。手工删除自动行情返回 409。

## 空库初始化

本项目处于开发阶段。下表列出七个业务应用的建表和字段迁移。新环境使用空 PostgreSQL 数据库。在 `backend/` 执行 `uv run python manage.py migrate`，或启动会自动迁移的 Web 容器。

| 迁移 | 前置条件 | 直接创建的对象 |
|---|---|---|
| `preferences.0001_initial` | 用户模型 | 账号偏好，独立于账本同步状态 |
| `market_data.0001_initial` | 无 | 资产、产品规则、价格、汇率、休市日共 5 张表。产品规则、价格引用共享资产 |
| `channels.0001_initial` | 用户模型 | 平台目录与个人渠道共 2 张表，按预置名单初始化公共平台 |
| `sips.0001_initial` | 用户、渠道和市场数据 | 计划、排期和缺汇率记录。安装计划与资产变更触发器及其函数 |
| `transactions.0001_initial` | 用户、渠道、市场数据和定投计划 | 交易、交易状态变更、赎回回单和余量结案。交易直接关联计划、个人渠道和共享资产 |
| `quote_sync.0001_initial` | 用户模型 | 行情同步状态 `quote_sync_quotesyncstate` |
| `sips.0002_deduction_history` | 定投计划与交易 | 扣款名额和对账记录，关联交易和交易状态变更 |
| `sips.0003_create_requests` | 定投扣款历史和用户 | 定投创建请求，关联账号及已建计划，移除计划表上的旧创建键和摘要 |
| `snapshots.0001_initial` | 用户和市场数据 | 每日快照以及价格、汇率依赖。价格依赖关联共享资产 |
| `snapshots.0002_snapshotrebuild` | 快照初始迁移和用户 | 每个用户至多一条未完成的快照重算任务，外键只关联用户 |
| `snapshots.0003_dailysnapshot_baseline_only` | 快照重算任务迁移 | 标记仅作期初基准的快照，已有记录默认保留为普通快照 |
| `snapshots.0004_rebuild_quote_range` | 期初基准迁移 | 记录快照更新时间、待补行情区间和下载请求标识 |
| `snapshots.0005_index_quote_uses_and_reprice_closes` | 待补行情区间迁移和市场数据 | 记录已完成估值的行情引用和各账本待重算日期，旧快照通过原后台任务补建引用 |

完整初始化按依赖关系执行全部迁移，以上七个应用共 24 张业务表、32 处外键。交易表建在计划和扣款历史之间，以保证双向引用能直接建立。快照表可独立安装，行情回补和交易变更通知由快照应用注册。两个排期触发器都由定投应用安装，回退其初始迁移时会先移除触发器和三个函数，再移除计划表。共享市场数据可以独立读写。

当前表结构与初始迁移一致的开发库直接执行迁移即可，新增任务表和基准标记时会保留已有快照。已登记同名旧迁移且表结构不同的开发库使用空库重建。卸载定投会连带回退依赖它的交易表，涉及回退的验证只在独立测试库执行。

## 验证

1. 在 `backend/` 运行 `uv run python manage.py makemigrations --check --dry-run` 和 `uv run python manage.py migrate --plan`。用 `uv run python manage.py sqlmigrate market_data 0001` 核对共享表的创建语句。
2. 执行 `uv run python manage.py test preferences channels.tests.test_migration market_data transactions.tests.test_migration transactions.tests.test_integration quote_sync sips.tests.test_migration snapshots.tests.test_migration snapshots.tests.test_dependencies snapshots.tests.test_quotes snapshots.tests.test_recalculate snapshots.tests.test_backfill`。测试核对真实外键、触发器、卸载和重新安装顺序、按账本回补行情与事务回滚。
3. 在根目录运行 `make lint`，在 `frontend/` 运行 `npm test` 和 `npm run build`，核对资产搜索、特殊代码、价格与汇率请求，以及个人详情和同步路由。

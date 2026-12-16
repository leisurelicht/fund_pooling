# 市场数据实施与验证

## 模块与入口

| 代码 | 责任 |
|---|---|
| `backend/market_data/models/` | `Asset`、`AssetRule`、`AssetPrice`、`FxRate`、`TradingHoliday` 及产品规则和汇率查询 |
| `backend/market_data/calendar.py`、`services/disclosure.py` | 开市日、时区、披露日期及缺口 |
| `backend/market_data/providers/` | 获取及校验基金净值、未复权收盘价和外汇参考价 |
| `backend/market_data/services/quotes.py` | 调用 `store_quotes`、`delete_manual_price`、`delete_manual_rate` 时先取得事务锁，统一检查来源和保存报价 |
| `backend/portfolio/quotes/sync.py` | 选取当前用户的持仓、定投和快照缺口，记录同步结果 |
| `backend/portfolio/apps.py`、`domain/snapshots.py` | 应用启动时订阅 `quotes_changed`。`repair_changed_quotes` 在报价写入后、事务提交前根据快照依赖修复估值和收益 |
| `frontend/src/api/marketData.ts`、`frontend/src/types/marketData.ts` | 行情接口及类型。资产详情、同步开关与同步结果仍归账本 |

价格与汇率在 Django Admin 中只读，手工写入从行情页面进入。新增来源或批量导入也应使用统一写入入口，避免直接更新报价而遗漏快照依赖。涉及账户锁的操作先取得市场数据锁，沿用日结和区间重算的加锁顺序。

## 接口

所有接口要求登录。市场数据接口不包含个人交易和持仓信息。

| 路径 | 方法与用途 |
|---|---|
| `/api/market-data/assets/` | GET 搜索与分页，POST 新建资产。已有代码返回 409 |
| `/api/market-data/assets/{code}/prices/` | GET 曲线，POST 手工报价，DELETE 删除手工报价 |
| `/api/market-data/prices/?code=…` | 同上。包含斜杠、点段、空白或非 ASCII 字符时用查询参数传入精确代码 |
| `/api/market-data/price-list/?code=…` | GET 区间内各类报价，包含参考净值 |
| `/api/market-data/fx-rates/` | GET 汇率列表，POST 手工汇率，DELETE 删除手工汇率 |
| `/api/portfolio/assets/{code}/`、`/api/portfolio/asset-detail/?code=…` | GET 当前用户的资产详情 |
| `/api/portfolio/assets/sync/` | POST 按当前用户设置同步。GET 仍可查询代码为 `sync` 的资产详情 |

两种价格查询都使用 `from`、`to`，曲线可选 `kind`。手工删除自动行情返回 409。

## 空库初始化

本项目处于开发阶段。三个业务应用各维护一份初始迁移。新环境使用空 PostgreSQL 数据库。在 `backend/` 执行 `uv run python manage.py migrate`，或启动会自动迁移的 Web 容器。

| 迁移 | 前置条件 | 直接创建的对象 |
|---|---|---|
| `market_data.0001_initial` | 无 | 资产、产品规则、价格、汇率、休市日共 5 张表。产品规则、价格引用共享资产 |
| `channels.0001_initial` | 用户模型 | 平台目录与个人渠道共 2 张表，按预置名单初始化公共平台 |
| `portfolio.0001_initial` | 用户模型、渠道和市场数据 | 13 张账本表。交易、定投和价格依赖引用 `market_data_asset`，交易和定投引用 `channels_userchannel`。安装计划变更和资产市场或状态变更触发器 |

市场数据和渠道可以分别安装。卸载账本时先移除两个定投触发器和三个相关函数，再移除账本表。独立市场表仍可正常读写。重新创建账本会重新安装触发器。

已有旧版应用迁移记录的开发环境应切换到空库或重建。当前版本没有跨版本升级路径，不能通过跳过迁移或伪造应用状态完成切换。卸载账本会删除个人交易和定投，验证时使用独立测试库。

## 验证

1. 在 `backend/` 运行 `uv run python manage.py makemigrations --check --dry-run` 和 `uv run python manage.py migrate --plan`。用 `uv run python manage.py sqlmigrate market_data 0001` 核对共享表的创建语句。
2. 执行 `uv run python manage.py test channels.tests.test_migration market_data portfolio.tests.test_migration portfolio.tests.test_quote_sync portfolio.tests.test_snapshot_dependencies portfolio.tests.test_snapshot_quotes`。测试核对真实外键、触发器、卸载和重新安装顺序、按账本回补行情与事务回滚。
3. 在根目录运行 `make lint`，在 `frontend/` 运行 `npm test` 和 `npm run build`，核对资产搜索、特殊代码、价格与汇率请求，以及个人详情和同步路由。

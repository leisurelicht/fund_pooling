# 用户偏好实施与验证

[设计说明](preferences-design.md)记录账号偏好和账本同步状态的边界。[设置页](../fund-holdings/implement/07-settings.md)汇总各卡片的交互。

## 接口

| 请求 | 读写范围 |
|---|---|
| `GET /api/preferences/` | 返回 `theme`、`green_up`、`price_sync_enabled`、`fx_sync_enabled`。未保存时分别为 `system`、`false`、`true`、`true`，不创建记录 |
| `PATCH /api/preferences/` | JSON 对象至少提交一项。主题允许 `system`、`light`、`dark`，开关只接受布尔值。未知字段、空对象或非法类型返回 400。成功返回全部偏好 |
| `GET /api/portfolio/sync-status/` | 返回 `price_synced_at`、`fx_synced_at` 和 `last_sync_failures`。从未同步时两个时间为 `null`，清单为 `[]`。不创建记录 |
| `POST /api/portfolio/assets/sync/` | 按任务开始时的开关同步，返回成功和失败计数。该路径的 GET 仍用于查询代码为 `sync` 的资产 |

这些请求均须认证。前端附带 `X-User-Id` 用于核对页面加载时的账号。该值与当前会话不符时返回 403。归属始终由登录会话决定，写请求使用现有 CSRF 机制。

## 写入与清理

1. `preferences.UserPreferences` 与 `portfolio.QuoteSyncState` 分别通过唯一外键关联用户。偏好按提交字段执行 `update_or_create`，并发首次写入由唯一键和事务保护。
2. `portfolio.quotes.sync` 开始时确定同步状态的主键。外部请求完成后只更新该主键，防止清空期间的旧任务恢复已删除的状态，或覆盖清空后重建的记录。
3. `/api/portfolio/data/stats/` 和 `/api/portfolio/data/clear/` 均通过 `sync_states` 统计同步记录。账号偏好不计入预览和删除范围。

## 前端

- `api/preferences.ts` 校验完整回执。`stores/preferences.ts` 按登录会话共享偏好、合并读取请求，保存时只提交变动项。回执中断时先恢复上一次确认值，再读取一次服务器。
- `composables/useAppearance.ts` 负责跟随系统、切换账号和窗口重新聚焦时刷新。`localStorage` 只缓存该用户的主题和涨跌配色。旧版本无账号标识的外观缓存不导入。
- Django 返回的 `index.html` 带当前已认证账号编号，响应不可共享缓存。入口脚本读取该账号的主题作为底色。匿名和 Vite 开发入口先跟随设备，确认账号后再应用偏好。
- `DataSourceCard.vue` 从偏好读取开关，从账本读取任务状态。手动同步后刷新状态和汇率，读取失败后重试只发 GET。

## 初始化与验证

使用空 PostgreSQL 库执行完整迁移。`preferences.0001_initial` 直接建立 `preferences_userpreferences`，`portfolio.0001_initial` 直接建立 `portfolio_quotesyncstate`。两张表分别引用用户，彼此没有迁移依赖。其他已登记旧版同名迁移的开发环境应从空库初始化。

| 检查项 | 方法 |
|---|---|
| 迁移与模型 | 在 `backend/` 运行 `uv run python manage.py makemigrations --check --dry-run` 和 `uv run python manage.py migrate --check` |
| 接口、外键、并发与清空 | `uv run python manage.py test preferences core.tests.test_system portfolio.tests.test_migration portfolio.tests.test_sync_status portfolio.tests.test_quote_sync portfolio.tests.test_data` |
| 缓存、跨账号、开关与清空回执 | 在 `frontend/` 运行 `npm test`，重点检查 `appearance`、`data-source-card` 和 `data-actions` |
| 构建与类型 | 根目录执行 `make lint`，在 `frontend/` 执行 `npm run build` |

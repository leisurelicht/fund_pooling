# fund_pooling

## 任务目标与交付

以用户可观察到的行为为准。改动业务逻辑时，交付可运行的修复或功能、能检出回归的测试，以及必要的迁移和文档。按需查阅 [README](README.md) 和 [领域文档](docs/)。设计文档解释取舍，实施文档记录操作和验证方法。

Django/DRF 与 Vue 3 + TypeScript 同源部署，PostgreSQL 存储数据。Django 处理 `/api/` 和 `/admin/`，页面路由由 Vue 接管。界面沿用现有主题变量和账号的涨跌配色。

## 业务边界

- **账号身份**由 Django Session 决定，登录须检查账号是否可用，公开接口显式放行。受保护请求复用 `frontend/src/api/` 下的 `ledger.ts` 和 `client.ts`，用 `X-User-Id` 核对发起账号，写入携带 CSRF 令牌。遇到 `session_user_changed` 停止原操作，禁止换账号重试。
- **交易和定投**使用用户渠道。份额、成本和在途资金由 `backend/transactions/domain` 重放，持仓与日结共用 `backend/portfolio/domain` 的估值。历史收益读取已结算快照，缺失行情保留缺口。保留写入的幂等和版本校验。
- **手动同步和日结**共用 `quote_sync`，考虑持有区间、定投备汇和历史快照缺口。共享行情由 `market_data.services.quotes` 写入或删除，`snapshots` 订阅变更，在同一事务内修复缺口或登记重算，避免共享模块依赖个人账本。
- **清空预览和回执**覆盖同一范围，仅清理当前账本及其同步记录，保留账号、偏好、预置渠道和共享行情。用隔离数据验证，勿提交 `.env`、`.history/`、真实账本、`database/pgdata/` 或备份。

## 验收标准

- 修复时重现原问题，验证修复和相关边界。检查失败时定位原因，修正后重跑受影响的检查。
- 代码交付前通过 `make lint` 和后端测试。在 `backend/` 运行 `uv run python manage.py test`，或在 Web 镜像包含本次改动时用 `make test`。
- 前端改动运行 `npm --prefix frontend test`，涉及构建时加跑 `npm --prefix frontend run build`。界面变更实际查看受影响的桌面和移动端状态。跨标签页会话变更用 `make test-e2e` 验证账号切换。
- 仅修改文档或指令时，核对内容和引用。指令变更还要验证实际加载效果。

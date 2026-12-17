# 快照实施与验证

[快照设计](snapshots-design.md)说明结算和历史修复的边界。[设置页实施](../fund-holdings/implement/07-settings.md)包含重算入口与结果验收。

## 代码与职责

| 位置 | 职责 |
|---|---|
| `backend/snapshots/models.py` | `DailySnapshot`、`SnapshotPriceDependency` 和 `SnapshotFxDependency` |
| `backend/snapshots/settlement.py` | 账本锁、日结、试算定稿和区间重算 |
| `backend/snapshots/returns.py` | 保存估值和收益依据，计算当前收益及跨日变化 |
| `backend/snapshots/quote_gaps.py` | 为同步流程查询缺失报价及所用估值依据 |
| `backend/snapshots/apps.py`、`repairs.py`、`price_changes.py` | 订阅 `quotes_changed`，计算价格与汇率变化的影响，在同一事务内修复快照 |
| `backend/snapshots/ranges.py` | 将历史交易变更影响的已存快照分成可重算的区间 |
| `backend/transactions/domain/` | 按结算日加载交易并重放份额与成本 |
| `backend/portfolio/domain/` | 提供持有区间与持仓估值 |
| `backend/quote_sync/` | `settle_snapshot --sync` 在日结前调用[行情同步](../quote-sync/quote-sync-implement.md)，按持仓、定投和快照需求补价 |
| `backend/preferences/` | 账号的行情同步开关和外观，重建快照时保持原值 |
| `frontend/src/api/snapshots.ts`、`frontend/src/types/snapshots.ts` | 提交重算，接收日期区间与执行结果 |

## 接口与调度

1. `GET /api/snapshots/?from=YYYY-MM-DD&to=YYYY-MM-DD` 按日期升序返回当前用户已存快照。两个边界可独立省略，查询不会触发重算。
2. `POST /api/snapshots/recalculate/` 接收 `from_date` 和 `to_date`，含首尾最多 365 天，截止日不得晚于上海当天。响应含 `recalculated`、`skipped` 和 `total`。
3. `docker/crontab` 在上海时间每天 23:50 执行 `settle_snapshot --sync`。在 `backend/` 可用 `uv run python manage.py settle_snapshot --user 用户名 --date YYYY-MM-DD` 补跑指定用户与日期。`--force` 会覆盖已完成的快照。
4. 日结和清空先取得市场数据共享锁，再锁用户。区间重算通过单独连接持有这两把锁，等冲突写入提交后再启动可重复读事务。报价写入使用排他锁，统一通过 `market_data.services.quotes` 发出变更通知。

## 初始化与回归

1. 空库运行全部迁移。`snapshots.0001_initial` 依赖用户和市场数据，创建三张表。价格依赖关联资产，价格及汇率依赖随所属快照删除。
2. 在 `backend/` 运行 `uv run python manage.py test snapshots transactions.tests.test_integration quote_sync data_management`，验证重建、定稿、重算、修复、并发及按用户清空。
3. `test_sip_confirmation_and_quote_repair` 从创建计划开始，重复调度并核对唯一交易。确认 500 元、50 份后，补入净值 11 元，检查市值 550 元、收益 50 元、在途清零及另一账号不可见。
4. 在 `frontend/` 运行 `npm test` 和 `npm run build`，核对设置弹窗、重算请求和交易回执提供的日期区间。

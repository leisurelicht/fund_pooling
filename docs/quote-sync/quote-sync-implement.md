# 行情同步实施与验证

[行情同步设计](quote-sync-design.md)说明如何选择报价和处理失败。[共享市场数据](../market-data/market-data-implement.md)记录行情维护入口和建表依赖。

## 接口

| 请求 | 行为 |
|---|---|
| `GET /api/quote-sync/status/` | 返回是否有持仓或待补历史价格 `has_price_targets`、`price_synced_at`、`fx_synced_at`、`last_sync_failures`。无记录时返回两个空时间和空数组，不建行、不访问外部来源 |
| `POST /api/quote-sync/` | 无需请求体。按当前用户的开关同步，返回 `as_of`、`price` 和 `fx`。每类均有 `success`、`failed`，其中 `price.failures` 列出价格明细 |

两个接口都使用登录会话，成功响应禁止缓存。前端发送 `X-User-Id` 校验页面所属账号。若与会话不符，返回 403。写请求还需 CSRF 令牌。用户编号不能用于选择其他人的账本。

`success` 仅统计有实际写入且已无缺口的资产或币种对。部分成功时，该项计入 `failed`，已写入的报价仍推进对应来源的成功时间。完全没有变化时不推进时间。状态中的 `last_sync_failures` 合并价格与汇率，逐项提供 `code`、`kind`、`date` 和 `reason`。一个资产可对应多条明细。

## 调用关系

| 位置 | 职责 |
|---|---|
| `backend/quote_sync/services.py` | `sync_quotes` 选定上海业务日、读取任务开始时的开关、协调两类同步并核对剩余缺口 |
| `backend/portfolio/domain/exposure.py` | `holding_intervals` 从交易重放中按日合并份额变化，返回当前持有资产历次持有的起止日期 |
| `backend/quote_sync/prices.py` | 合并持有期间、起始估值和历史缺价。按资产及净值、收盘价分别查询，复用市场披露日历和持仓估值时点 |
| `backend/quote_sync/fx.py` | 汇总美元持仓、`sips.queries.usd_rate_dates` 和快照需要的日期，折算到可用的欧洲央行报价日，排除已有汇率 |
| `backend/market_data/services/quotes.py` | `store_quotes` 批量保存报价，保护手工值，在事务内通知 `snapshots.repairs` 修复受影响的快照 |
| `backend/snapshots/quote_gaps.py` | 提供快照待补的价格、估值依据与汇率，即使持仓已清零也可查询 |
| `frontend/src/api/quoteSync.ts`、`frontend/src/types/quoteSync.ts` | `fetchSyncStatus` 与 `syncQuotes` 分别读取状态和发起同步，检查时间、计数及失败明细 |
| `frontend/src/components/settings/DataSourceCard.vue` | 通过账号偏好调整开关。同步结束或回执中断后刷新状态与汇率。读取失败时重试只发 GET |

`settle_snapshot --sync` 在日结前调用 `sync_quotes`，截止时刻取当前时间与目标日结算截止时间的较早者。`manual=False` 只按实际需求取汇。设置页手动同步在汇率开关开启时也检查最近一份参考汇率。省略 `--sync` 时先用库内行情结算，历史日期写入后再按缺口补价。

自动同步不修改交易的成交汇率或定投期次。已存在的报价可直接修复历史缺口。网络请求发生在报价写入事务外，某批报价因快照修复失败回滚时，其他批次仍可继续。

## 历史补算

- `sync_snapshot_quotes` 在后台重新核对用户开关和剩余缺口，复用常规同步的来源、披露规则、存储、修复和结果记录。范围按快照日期过滤，允许读取日期更早的价格及对应的欧洲央行参考日。历史补算不附带同步其他持仓、最新汇率或定投备汇。
- 价格按资产和种类合并，美元汇率按参考日去重。已手工补齐、来源关闭或尚未到期时跳过相应外部请求。写入后由快照订阅者修复受影响的历史收益，避免再次逐日重放交易。
- 回写状态时在短事务里读取最新失败清单，按资产或币种对、行情类型和日期替换本次实际请求的条目。网络失败不会抹去其他同步结果或阻塞已经完成的快照。

## 数据归属与安装

- 从空 PostgreSQL 数据库执行 `uv run python manage.py migrate`。`quote_sync.0001_initial` 直接创建 `quote_sync_quotesyncstate`，只依赖用户模型。`QuoteSyncState.user` 为一对一关系，管理后台仅供查看。`portfolio` 不再建表。
- 开发阶段没有旧表转换迁移。其他使用旧结构的环境应从空库初始化。单独卸载、重装同步应用会丢失最近任务记录，这类验证仅在隔离测试库执行。
- `/api/data-management/stats/` 与 `/api/data-management/clear/` 使用 `sync_states` 统计并清理本人的任务状态，保留账号偏好和共享行情。任务结束只更新开始时记录的主键，避免在清空后重建旧状态。

## 验证

1. 在 `backend/` 运行 `uv run python manage.py check`、`uv run python manage.py makemigrations --check --dry-run`、`uv run python manage.py migrate --check`。
2. 运行 `uv run python manage.py test quote_sync market_data sips snapshots portfolio preferences transactions`。迁移测试核对状态表、唯一外键和重装后的数据隔离。行情源使用固定测试数据。
3. `quote_sync.tests.test_integration` 覆盖首次美元扣款前备汇、重复调度、定投确认、行情补齐与快照回补。扣款 100 美元、汇率 7、确认 10 份，按净值 11 和汇率 8 估值，成本 700 元、市值 880 元、收益 180 元。缺汇率时，先取得的次日汇率不能代替原扣款日汇率。补齐后重跑原期只产生一笔交易。另有单批回滚重试和跨时区用例。
4. `quote_sync.tests.test_sync` 覆盖清仓重开和同日跨渠道全额转移，验证同一只基金在转移前后连续持有时只请求一次报价。
5. 在 `frontend/` 执行 `npm test`、`npm run build`，在根目录执行 `make lint`。检查数据源开关、回执中断、账号变更、手动汇率维护与清空账本。
6. `quote_sync.tests.test_snapshot_rebuild` 验证白天补算、跨批合并、仅缺历史基准、开关与手工报价、来源失败、真实后台线程、进程中断、并发清空与接续重算。

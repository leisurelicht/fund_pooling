# 快照实施与验证

[快照设计](snapshots-design.md)说明结算和历史修复的边界。[设置页实施](../fund-holdings/implement/07-settings.md)包含重算入口与结果验收。

## 代码与职责

| 位置 | 职责 |
|---|---|
| `backend/snapshots/models.py` | `DailySnapshot`、`SnapshotPriceDependency`、`SnapshotFxDependency` 和 `SnapshotRebuild` |
| `backend/snapshots/settlement.py` | 账本锁、日结、试算定稿和按日期顺序重算 |
| `backend/snapshots/rebuilds.py` | 接收 `ledger_changed`，合并重算起点、提交后调度、分批续算及手动修复 |
| `backend/snapshots/gaps.py` | 汇总各账本的日结覆盖范围，加锁复查疑似缺口，只登记重算任务 |
| `backend/snapshots/returns.py` | 保存估值和收益依据，计算当前收益及跨日变化 |
| `backend/snapshots/quote_gaps.py` | 为同步流程查询缺失报价及所用估值依据 |
| `backend/snapshots/apps.py`、`repairs.py`、`price_changes.py` | 订阅 `quotes_changed`，计算价格与汇率变化的影响，在同一事务内修复快照 |
| `backend/snapshots/ranges.py` | 按上海日结时点确定末日，把连续自然日分成可手动恢复的区间 |
| `backend/transactions/domain/` | 按结算日加载交易并重放份额与成本 |
| `backend/transactions/queries.py` | 按用户查询实际发生资金或成交变动的首日，含定投和分次赎回 |
| `backend/portfolio/domain/` | 提供持有区间与持仓估值 |
| `backend/quote_sync/` | `settle_snapshot --sync` 在日结前调用[行情同步](../quote-sync/quote-sync-implement.md)，按持仓、定投和快照需求补价 |
| `backend/preferences/` | 账号的行情同步开关和外观，重建快照时保持原值 |
| `frontend/src/api/snapshots.ts`、`frontend/src/types/snapshots.ts` | 查询任务状态，提交手动重算，接收日期区间与执行结果 |
| `frontend/src/composables/useSnapshotRebuild.ts`、`components/app/SnapshotRebuildNotice.vue` | 登录后显示本人进度和补救入口，任务结束时刷新总览和分析 |

## 接口与调度

账本读写共用[页面账号检查](../transactions/transactions-implement.md#接口)，避免其他标签页切换会话后重算错误的账本。交易回执中的 `recalculate_ranges` 从最早受影响日开始按自然日分段，包含尚未建快照的日期。场外赎回以实际成交日为起点，单纯的份额占用和释放不触发重算。

1. `GET /api/snapshots/?from=YYYY-MM-DD&to=YYYY-MM-DD` 按日期升序返回当前用户已存快照，排除仅供期初估值的基准行。两个边界可独立省略，查询不会触发重算。
2. `GET /api/snapshots/rebuild-status/` 返回 `status`、`ranges`、`error`。没有任务时为 `idle`，另返回本人已结算记录数 `settled_count`（含期初基准，排除试算）与最近一次快照更新时间 `history_updated_at`。重放中为 `pending`，等待行情回补时为 `syncing`。重放超过两分钟没有进展时为 `delayed`，计算失败时为 `failed`。后两种情况提供手动入口。查询不会修改任务。
3. `POST /api/snapshots/recalculate/` 接收 `from_date` 和 `to_date`，含首尾最多 365 天，截止日不得晚于上海当天。响应含 `recalculated`、`skipped` 和 `total`。
4. `docker/crontab` 在上海时间每天 23:50 执行 `settle_snapshot --sync`。在 `backend/` 可用 `uv run python manage.py settle_snapshot --user 用户名 --date YYYY-MM-DD` 补跑指定用户与日期。`--force` 会覆盖已完成的快照。

## 历史缺口检测

Web 容器完成迁移并启动 Gunicorn 时，`docker/entrypoint.sh` 在后台运行一次 `detect_snapshot_gaps`。`docker/crontab` 在上海时间每小时第 5 分钟再次执行。检查只登记任务，由每分钟运行的 `rebuild_snapshots` 消费。单独运行 Django 开发服务器时没有容器调度，可在 `backend/` 依次执行 `uv run python manage.py detect_snapshot_gaps` 和 `uv run python manage.py rebuild_snapshots` 验证同一流程。

1. 检查上限固定为本次开始时已到期的最后一个上海日结日。当天尚未到 23:50 的试算不触发检测，已到期仍标为试算的日期按漏结处理。
2. `first_posting_dates` 按用户聚合最早生效日，排除已作废和渠道归属不符的交易。买入含定投扣款和后来退款的申购，场外赎回以最早一笔实际回单为准。没有资金或持仓变动的账本跳过。
3. 对已定稿日期做分组统计。用户与日期唯一，因此日期总数覆盖整个区间且期初标记不占用真实交易日时，可以跳过该账本。对于候选账本，先锁用户，再重新查询首日和实际日期序列，避免读到已被清空或补齐的旧范围。若仅缺首日前一天的基准，从首日登记，由重算任务补建基准。
4. `queue_rebuild` 只新增任务或把待处理起点提前。重复检查不会刷新进度时间，不会自动重试失败任务，也不在检查进程内启动重算线程。缺少价格或汇率的正式快照仍算已日结，由行情回补流程修复。

## 自动重算与恢复

1. 写入交易时在用户锁内通知快照应用。`queue_rebuild` 在同一事务内保留最早的待处理日期，无需事先存在快照。`rebuild_through` 在上海时间 23:50 前取昨天，之后取今天。若当天已经有试算，也要刷新它，日终前仍标为 `pending_close`。回滚会同时取消任务和提交回调。重复读取回执不会再次调度。
2. `transaction.on_commit` 将任务交给当前进程的单线程执行器。容器每分钟执行 `rebuild_snapshots`，接续重启或调度中断后仍未完成的任务。也可在 `backend/` 执行 `uv run python manage.py rebuild_snapshots`。已标记失败的任务等待手动修复或新的相关交易变更。
3. 每批最多处理 30 个连续自然日，重算区间不受手动请求 365 天上限的限制。每批从 `from_date` 开始，成功后从批次末日的下一天继续。与日结和清空一样，先取市场数据共享锁，再锁用户。重算通过单独连接持有这两把锁，等冲突写入提交后再启动可重复读事务。每批同时提交快照和下一起点，释放锁后重新读取任务。若有更早的交易进入，下一批从更早日期开始。报价写入使用排他锁，通过 `market_data.services.quotes` 发出变更通知。
4. `recalculate_days` 按账本和当日估值时点逐日写入，更新已有记录时保留主键。若首日前一天缺少正式结果，`_ensure_previous` 先按该日的流水和行情结算。最初为计算首日收益而新建的基准标记为 `baseline_only`，只参与差额计算。之后若有更早的交易覆盖该日，就转为普通快照。
5. 行情不足时仍保存快照和依赖，补价后修复。计算失败时回滚失败日，任务停在该日，即使它还没有快照。手动修复必须覆盖当前任务起点才能推进。修复首段后后台接续剩余日期，全部完成后删除任务。
6. 页面收到交易回执时立即核对状态，按首段起点和末段终点显示剩余日数。执行期间每两秒检查，空闲时每分钟检查。补算结束或两次空闲查询之间快照数量、更新时间变化时，刷新当前页面的总览、持仓、收益分析或数据源状态。页面隐藏后暂停查询，恢复可见时再查。关闭回执或网页不影响服务器执行。

## 补算后的行情回补

1. 每批重放、设置页手动重算及未预同步的单日历史补算，都在写入快照的事务内检查成功日期的价格与汇率依赖。包括沿用旧价的估值、初始持仓及前日基准，不仅检查当日的缺价数。只登记有对应同步开关开启的缺口。
2. 同一条 `SnapshotRebuild` 保存剩余的日历起点和待补行情区间。每批合并区间并更新请求标识，最后一批完成后清空日历起点。若中途有日期失败，先补已成功部分的行情，保留失败日位置及错误。
3. 重放任务退出快照事务、释放市场与账本锁后，直接调用 [行情同步](../quote-sync/quote-sync-implement.md#历史补算)。手动重算在提交后调度同一后台任务，接口无需等待网络响应。不同进程通过单账本 PostgreSQL 会话锁避免重复下载，连接断开时自动释放，现有定时任务可接续未确认的请求。
4. 共享报价写入后按现有依赖修复估值和相邻日收益。完成时只清除匹配原请求标识的区间，期间登记的新任务会继续执行。未披露、来源失败的报价保留依赖，下次行情同步时重试，避免每分钟重复请求。

## 初始化与回归

1. 空库运行全部迁移。`snapshots.0001_initial` 创建每日快照与价格、汇率依赖。`snapshots.0002_snapshotrebuild` 新增以用户为主键的任务表。`snapshots.0003_dailysnapshot_baseline_only` 为每日快照增加期初标记，原有快照默认是普通快照。`snapshots.0004_rebuild_quote_range` 增加快照更新时间、待补行情区间、请求标识和任务完整性约束。清空账本会删除该用户的任务。
2. 在 `backend/` 运行 `uv run python manage.py test snapshots transactions.tests.test_integration quote_sync data_management`，验证重建、定稿、重算、修复、并发及按用户清空。
3. `test_sip_confirmation_and_quote_repair` 从创建计划开始，重复调度并核对唯一交易。确认 500 元、50 份后，补入净值 11 元，检查市值 550 元、收益 50 元、在途清零及另一账号不可见。
4. `snapshots.tests.test_rebuilds` 验证提交与回滚、跨批次更正、定投扣款、后台改账、缺日失败与清空。`snapshots.tests.test_backfill` 验证空账本、跨月与闰年、期初基准、盘中试算和补价后的收益。测试默认显式运行任务，提交回调测试会开启实际后台线程。
5. 在 `frontend/` 运行 `npm test` 和 `npm run build`。其中 `tests/snapshot-rebuild.test.mjs` 核对进度、账号隔离、收益刷新和手动修复入口。
6. `snapshots.tests.test_gaps` 验证历史定投、停机漏结、过期试算、期初基准、重复与并发检查、失败保护和清空后的复查。`snapshots.tests.test_migration` 验证重建快照表以后，只运行检查和现有消费命令就能从旧交易恢复快照。

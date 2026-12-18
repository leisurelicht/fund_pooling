# 交易应用与验证

## 入口与职责

| 代码位置 | 职责 |
|---|---|
| `backend/transactions/models.py` | 交易 `Transaction`、状态历史 `TransactionStatusChange`、赎回回单 `RedemptionReceipt`、余量结案 `RedemptionCancellation` |
| `backend/transactions/domain/` | `applications.py` 计算申请与确认日期。`ledger.py` 按日加载交易与成交。`balances.py` 重放份额、成本和成对转移。`ledger_writes.py` 校验每个受影响日期的可用份额和赎回占用 |
| `backend/transactions/services/` | 录入、确认、分次赎回、转移、更正与撤销。`locking.py` 在账本锁内锁定关联计划和交易，多笔流水按主键顺序加锁。`export.py` 生成 CSV 行 |
| `backend/transactions/queries.py` | 共用流水筛选、状态历史与对侧查询，在一次响应内复用转移成本和赎回份额计算 |
| `backend/transactions/views/`、`serializers/` | 解析请求与版本。`serializers/receipts.py` 统一计算受影响的连续日期范围，写入服务不直接访问快照 |
| `frontend/src/api/ledger.ts` | 统一为受保护请求附带页面账号，保留版本与幂等请求头，下载时核对响应账号 |
| `backend/sips/` | 生成扣款、占用或释放名额、核对补位。通过交易与状态记录追溯原扣款 |
| `backend/portfolio/domain/position.py` | 根据重放结果计算市值、收益和分组。交易表单的持仓选项复用这项只读查询，写入时另行检查交易历史 |
| `backend/snapshots/` | 订阅交易变更，按账本合并待重算日期，提交后按自然日补齐和重算历史快照 |
| `frontend/src/api/transactions.ts`、`frontend/src/types/transactions.ts` | 交易页、全局记账、资产详情、定投对账和设置导出直接使用交易接口与类型 |
| `frontend/src/components/transactions/actions.ts`、`frontend/src/composables/useTransactionActions.ts` | 分离操作标识和文案，打开对话框前重新读取交易，账号切换时丢弃旧响应 |

## 交易变更与快照

交易写入服务、定投扣款、后台管理与演示命令在用户锁内调用 `notify_ledger_change`。该函数通过 `ledger_changed` 发送用户编号和最早受影响的日期。修改交易日须同时考虑原日期和新日期，定投补位对账须覆盖两笔扣款。快照模块在同一事务中记录任务，详见[自动重算与恢复](../snapshots/snapshots-implement.md#自动重算与恢复)。

交易回执的 `recalculate_ranges` 从变更生效日覆盖到最近应结算日，有当日试算时一并刷新。每段最多 365 个自然日，未生成过快照的账本也会返回受影响区间。只改备注、释放未成交份额和重复读取原回执都不会创建任务。成功删除待确认的申购即使只返回 204，也会触发相关快照更新。

## 并发读写与后台更正

- `accounts.locks.locked_book` 在事务内以 `FOR NO KEY UPDATE` 锁定用户行。写入同一账本的入口都要先取得这把锁。这样同一用户的写入和重算仍要排队，后台操作日志引用操作人时可以同时完成外键校验。批量操作按用户主键升序锁定账本。
- 修改交易时依次锁定账本、关联计划和交易。交易后台仅允许修改备注和更正未成交申请。定投实扣只能更正金额或备注，删除仅开放给没有成交回单的待确认手工申请。批量删除会在锁内复查整组选中记录。
- 后台编辑交易、计划、个人渠道、资产和偏好时，表单携带页面打开时的 `updated_at`。提交时先校验页面版本，再在锁内或条件更新中核对数据库版本。若在表单校验后又发生变动，返回 409，重新打开记录后再处理。
- 总览、持仓、资产详情、交易列表与详情、定投列表、行情和重算状态等多查询接口在短只读事务中使用 `REPEATABLE READ`，直到预取和序列化完成。每个请求读取一个已提交版本。历史重算仍按批提交，跨请求的进度以重算状态为准。

## 接口

登录后访问 `/transactions`。以下路径均以 `/api/transactions/` 开头。

受保护的读写请求共用 `ledgerRequest`，包括共享行情和退出登录。它在异步获取 CSRF 令牌前固定页面账号，调用方已指定 `ownerId` 时沿用该值。导出使用 `ledgerDownload`，还要核对响应中的账号编号才能保存文件。

后端默认权限 `core.permissions.SameSessionUser` 核对必传的 `X-User-Id`。缺失或与登录会话不一致时返回 403 和错误码 `session_user_changed`。数据归属始终由登录会话决定。前端收到该错误后停止原页面的读写，不得换成新账号重试旧交易。首次识别会话的例外和标签页间的通知见[多标签页账号校验](../accounts/accounts-auth-design.md#38-多标签页账号校验)。

| 方法 | 相对路径 | 用途 |
|---|---|---|
| GET、POST | 根路径 | 分页筛选流水、待确认列表和新增交易 |
| GET、PATCH、DELETE | `{id}/` | 查看回单和状态历史、修改或删除允许变更的交易 |
| GET、POST | `{id}/confirm/` | 估算确认日、登记平台实际结果 |
| POST | `{id}/void/`、`{id}/restore/` | 撤销交易、核对并恢复作废的定投实扣 |
| GET | `entry-rate/`、`holding-options/` | 按交易日读取汇率和可选持仓 |
| POST | `transfer/` | 原子创建转出与转入两笔交易 |
| GET | `export/` | 导出当前账号的全量流水 CSV |

导出入口位于设置页。清空与统计涉及整个账本，仍使用 `/api/data-management/` 下的接口。清空前先核对当前账号，按依赖顺序在同一事务内删除个人数据。

## 数据库初始化与关联

开发阶段按新结构在空 PostgreSQL 库执行 `uv run python manage.py migrate`。已登记拆分前迁移的其他环境需重新初始化，不提供旧表名、旧路由或兼容迁移。

1. `sips.0001_initial` 建立计划、创建请求、排期及缺汇率记录。计划引用个人渠道和共享资产，创建请求引用账号和可选的计划。
2. `transactions.0001_initial` 直接建立四张 `transactions_` 表。交易引用用户、个人渠道、共享资产和可选计划。状态历史、回单、结案均关联原交易。
3. `sips.0002_deduction_history` 建立扣款名额和对账记录。对账记录关联原作废操作及本次实际核对的补位交易。单独回退交易时，这两张表随交易移除，定投计划和创建请求保留。

`transactions.0001_initial` 直接声明当前约束。场外申购确认后必须保存确认日和含费确认金额。场外赎回每次成交都写入 `RedemptionReceipt`，交易上的毛额、净款、费用和净值由回单汇总。成交净值不同时，汇总净值留空。任一笔费用未知时，汇总费用也留空。

转出份额为负，转入为正，同组同类型仅能有一笔。PostgreSQL 在事务提交时验证转移两侧和赎回回单，允许分步写入、整组撤销与整本清空。回退时随表移除相应触发器和函数。

`quote_sync.0001_initial` 独立创建用户同步状态，`portfolio` 无数据表。快照保留自身的行情依赖，按账本和日期重算，不为每笔交易另设快照外键。各应用的建表清单见[市场数据实施说明](../market-data/market-data-implement.md)。

## 回归验证

- 在 `backend/` 运行 `uv run python manage.py test core.tests.test_book_concurrency`。这些回归用独立 PostgreSQL 连接在指定 SQL 或保存阶段交错执行请求，覆盖行情写回、后台冲突、定投扣款和快照一致性。仅外部行情使用固定数据。

- `core.tests.test_session_owner` 遍历受保护操作，使用有效 CSRF 令牌检查未传编号和沿用旧账号时的拒绝结果，并核对 OpenAPI 声明。`frontend/tests/ledger-api.test.mjs` 覆盖跨页通知、异步请求与迟到的响应。
- `core.tests.test_ledger_boundaries` 检查领域与服务层的导入方向，避免持仓和日结调用写入服务。
- `transactions.tests.test_integration` 验证定投成交后的分次赎回。申请占用与余量释放会改变持仓可用份额，只有成交和撤销成交需要重算相应历史。另用两个账号验证旧页面不能读写另一个账本。
- `transactions.tests.test_void` 模拟对账回执生成失败，检查交易、名额和对账记录一起回滚。`transactions.tests.test_integration` 验证恢复原扣款后重算前后的快照和持仓，以及无法撤销已有转移的买入。
- `frontend/tests/transaction-actions.test.mjs` 验证重复点击、失效流水、账号切换及快照回执发布。
- 在 `backend/` 运行 `uv run python manage.py makemigrations --check --dry-run` 和 `uv run python manage.py spectacular --validate --fail-on-warn --file /dev/null` 检查迁移与接口契约。
- 运行 `uv run python manage.py test transactions sips snapshots portfolio quote_sync channels`。`transactions.tests.test_migration` 核对物理表、外键、内容类型与回退顺序，卸载和重装场景仅使用隔离测试库。
- `transactions.tests.test_integration` 从没有快照的账本重复生成同一期 500 元扣款，部分确认 400 元、40 份，再跨渠道转移 10 份。验证名额与投入只计一次，两个渠道剩余成本分别为 300 和 100 元。重算最后一日的市值和持有收益应与持仓页一致，重复重算沿用原快照。
- `transactions.tests.test_entry` 和 `transactions.tests.test_transfer` 直接验证数据库约束，覆盖缺失确认金额、回单被单独删除、成交合计错误、转出符号错误、单边修改及撤销。
- 在 `frontend/` 运行 `npm test` 和 `npm run build`。`tests/transactions-api.test.mjs` 校验交易请求路径、方法与版本。`tests/data-actions.test.mjs` 验证导出。在项目根目录执行 `make lint`。

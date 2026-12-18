# 定投实施与验证

[定投设计](sips-design.md)说明职责和数据归属。[定投配额设计](sips-quota-design.md)说明扣款占位、历史补跑和恢复核对。[定投页面与操作验收](../fund-holdings/implement/05-sips.md)保留各场景的交互细节。

## 入口和代码

| 位置 | 职责 |
|---|---|
| `backend/sips/models.py` | 新建请求、计划、排期版本、缺汇率记录、期次占用和对账决定 |
| `backend/sips/views.py`、`serializers.py` | 参数格式、分页、请求版本与计划卡片响应 |
| `backend/sips/domain/` | 校验条款，按原周期、日历、历史版本与占用推导执行日期 |
| `backend/sips/queries.py` | `deduction_rows` 统一匹配计划、账号、资产、渠道、来源、场所与买入类型。实扣查询用于预取历史、补记判重、名额管理和美元定投备汇 |
| `backend/sips/services/` | `creation.py` 处理登记、确认和放弃，`plans.py` 处理版本化编辑，`scheduler.py` 分计划调度，新建实际扣款时通知快照应用从扣款日起按自然日补算，`deductions.py` 与 `quota.py` 处理扣款和名额，`reconciliation.py` 核对原笔与补位 |
| `backend/quote_sync/fx.py` | 读取 `sips.queries.usd_rate_dates`，合并持仓和快照需求后[同步汇率](../quote-sync/quote-sync-implement.md) |
| `backend/transactions/services/` | 录入、确认、撤销和恢复时统一维护流水状态及份额，按受影响日期校验后续交易 |
| `frontend/src/composables/useSIPPlanPage.ts`、`useSIPPlanEditor.ts`、`useSIPPlanStatus.ts` | 协调分页定位、待确认列表、表单与计划状态操作。切回标签页时刷新待确认请求和当前计划页 |
| `frontend/src/composables/useSIPCreation.ts` | 每个打开的表单独立登记、确认、放弃及核对，切换账号、离开页面或清空后停止处理迟到响应 |
| `frontend/src/stores/sips.ts`、`stores/calendarNotice.ts` | 定投只在本地记住该账号的上次渠道。日历提示只在当前标签页的登录会话中记住关闭状态 |
| `frontend/src/api/sips.ts`、`frontend/src/types/sips.ts` | 列表筛选、创建与修改请求、计划类型。定投页和记账选择器共用 |

## 接口与调度

| 请求 | 约定 |
|---|---|
| `GET /api/sips/` | 只读当前用户的计划。可按资产和渠道筛选，按 `locate` 定位计划所在页 |
| `POST /api/sips/create-requests/` | 必传 UUID 格式的 `Idempotency-Key` 和完整条款。新登记返回 201，同一账本同键同条款返回 200 和原请求的最新状态，换条款返回 409 |
| `GET /api/sips/create-requests/` | 不缓存，只返回当前账本未到期的待确认请求，按创建时间倒序排列 |
| `GET /api/sips/create-requests/{id}/` | 核对服务端签发的编号。返回原条款、状态、到期时间以及成功时的 `plan_id` |
| `DELETE /api/sips/create-requests/{id}/` | 放弃待确认请求，重复操作仍返回已放弃。已过期则返回过期状态，已创建返回 409 并保留计划 |
| `POST /api/sips/` | 仅接受 `request_id`。首次确认返回 201，重复确认返回 200 和同一计划的最新卡片。放弃或过期后确认返回 409 |
| `PATCH /api/sips/{id}/` | 前端通过 `X-SIP-Plan-Version` 传递已读版本。状态变更与排期条款分别提交 |
| `/api/transactions/` | 实扣的补录、确认、撤销和恢复沿用交易接口 |

### 重试与放弃

1. 前端一次保存依次登记、确认。登记响应丢失时，当前表单在内存中保留键和原条款，点击「核对登记」用同一键重试。重试只取回登记结果，待确认时由用户选择确认或放弃。
2. 确认或放弃响应丢失时，先查询该编号。已创建则定位原计划，仍待确认才允许继续操作。刷新页面只读待确认列表，打开详情时再核对一次。核对失败时暂停相关写入。
3. 请求自登记起 24 小时有效。服务端按 `plan_id`、`cancelled_at` 和 `expires_at` 判断状态。到期无需定时任务。已完成、放弃或过期的记录保留至清空，防止同键重试重新开启请求。
4. 登记、确认、放弃和账本清空共用用户行锁。其他账号或清空后的旧编号返回 404。清空回执的 `sip_create_requests` 包含全部状态。
5. 确认待处理请求时，先检查有效期，再锁定共享资产并核对个人渠道。等待期间也可能到期，因此取得锁后再次检查，达到截止时间就返回 409。核对资产身份和币种后，创建计划与关联请求在同一事务中提交。

### 扣款调度

`docker/crontab` 在上海时间每天 09:00 运行 `generate_sip_orders`。按日期重跑使用 `uv run python manage.py generate_sip_orders --date YYYY-MM-DD`，仅处理指定日期。命令会写入所有符合条件的账本，演练请用测试库。

### 后台维护

管理后台只允许调整未结束计划的未来条款。保存时先锁账本，再锁计划并核对版本和期数。已生成的实扣保留原金额和交易日。新建、暂停、恢复和结束由定投业务入口处理，后台不提供删除。资产代码仅能在新增资产时填写，避免修改市场或申购状态触发排期变更时同时更换唯一键，阻塞扣款的外键校验。

## 初始化与回归

1. 在空 PostgreSQL 库执行完整迁移。`sips.0001_initial` 创建计划、创建请求、排期和缺汇率记录四张表，并在计划和资产上安装触发器。登记键与提交内容只存入 `SIPCreateRequest`，同一账号内登记键唯一。`transactions.0001_initial` 建立交易和状态记录后，`sips.0002_deduction_history` 才建立扣款名额和对账记录。详见[初始化顺序](../market-data/market-data-implement.md#空库初始化)。
2. 在 `backend/` 运行 `uv run python manage.py test sips transactions.tests.test_migration transactions.tests.test_void transactions.tests.test_integration quote_sync.tests.test_integration data_management snapshots.tests.test_recalculate`。迁移测试核对交易建表前的请求表约束、计划表字段和排期触发器，并验证回退和重装交易时已登记的请求仍可查询。其余测试覆盖重复执行、补位、交易状态、清空统计和行情回补后的收益更新。
3. 在 `frontend/` 运行 `npm test` 和 `npm run build`。`tests/sip-create-recovery.test.mjs` 覆盖回执丢失和状态核对，`tests/sip-plan-actions.test.mjs` 验证跨标签页刷新、版本请求和翻页定位。检查定投页、补记选择器与清空预览。

单独验证定投确认时，在 `backend/` 运行 `uv run python manage.py test sips.tests.test_plan_writes`。

| 回归场景 | 验证方法 | 预期结果 |
|---|---|---|
| 等待资产锁期间到期 | 一个连接持有资产行锁，另一个连接发起确认。PostgreSQL 报告锁等待后，将测试时钟推进到截止时刻再释放锁 | 返回 409，请求已过期且未关联计划，计划表没有新增记录 |
| 关联回执违反约束 | 在计划插入后、关联前给请求写入放弃时间，触发数据库互斥约束 `sip_request_single_outcome` | 两次写入一起回滚，原请求仍待确认。用原编号重试返回 201，再次确认返回 200，计划编号一致且仅有一份计划 |

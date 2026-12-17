# 定投实施与验证

[定投设计](sips-design.md)说明职责和数据归属。[定投页面与操作验收](../fund-holdings/implement/05-sips.md)保留各场景的交互细节。

## 入口和代码

| 位置 | 职责 |
|---|---|
| `backend/sips/models.py` | 计划、排期版本、缺汇率记录、期次占用和对账决定 |
| `backend/sips/views.py`、`serializers.py` | 参数格式、分页、请求版本与计划卡片响应 |
| `backend/sips/domain/` | 校验条款，按原周期、日历、历史版本与占用推导执行日期 |
| `backend/sips/queries.py` | `deduction_rows` 统一匹配计划、账号、资产、渠道、来源、场所与买入类型。实扣查询用于预取历史、补记判重、名额管理和美元定投备汇 |
| `backend/sips/services/` | `plans.py` 处理建单和版本化编辑，`scheduler.py` 分计划调度，新建实际扣款时通知快照应用从扣款日起按自然日补算，`deductions.py` 与 `quota.py` 处理扣款和名额，`reconciliation.py` 核对原笔与补位 |
| `backend/quote_sync/fx.py` | 读取 `sips.queries.usd_rate_dates`，合并持仓和快照需求后[同步汇率](../quote-sync/quote-sync-implement.md) |
| `backend/transactions/services/` | 录入、确认、撤销和恢复时统一维护流水状态及份额，按受影响日期校验后续交易 |
| `frontend/src/composables/useSIPPlanPage.ts`、`useSIPPlanEditor.ts`、`useSIPPlanStatus.ts` | 分别协调分页定位、创建回执核对和计划状态操作，账本变化后刷新当前目标页 |
| `frontend/src/stores/sips.ts`、`stores/calendarNotice.ts` | 按账号保存待核对的创建请求和上次渠道。日历提示只在当前标签页的登录会话中记住关闭状态 |
| `frontend/src/api/sips.ts`、`frontend/src/types/sips.ts` | 列表筛选、创建与修改请求、计划类型。定投页和记账选择器共用 |

## 接口与调度

| 请求 | 约定 |
|---|---|
| `GET /api/sips/` | 只读当前用户的计划。分页前按资产、渠道或创建请求筛选 |
| `POST /api/sips/` | 前端通过 `Idempotency-Key` 标识一次创建。同一键和内容重试返回原计划，提交不同内容返回冲突 |
| `PATCH /api/sips/{id}/` | 前端通过 `X-SIP-Plan-Version` 传递已读版本。状态变更与排期条款分别提交 |
| `/api/transactions/` | 实扣的补录、确认、撤销和恢复沿用交易接口 |

`docker/crontab` 在上海时间每天 09:00 运行 `generate_sip_orders`。按日期重跑使用 `uv run python manage.py generate_sip_orders --date YYYY-MM-DD`，仅处理指定日期。命令会写入所有符合条件的账本，演练请用测试库。

## 初始化与回归

1. 在空 PostgreSQL 数据库执行完整迁移。`sips.0001_initial` 创建三张计划侧表，安装计划和资产两个触发器。`transactions.0001_initial` 建立交易与状态记录。`sips.0002_deduction_history` 建立期次占用和核对记录，分别引用交易与状态变更。详见[初始化顺序](../market-data/market-data-implement.md)。
2. 在 `backend/` 运行 `uv run python manage.py test sips transactions.tests.test_void transactions.tests.test_integration quote_sync.tests.test_integration data_management snapshots.tests.test_recalculate`。验证物理外键、重复执行、补位、交易状态和清空统计，以及从空账本扣款、历史快照自动补齐到汇率和收益更新的完整流程。
3. 在 `frontend/` 运行 `npm test` 和 `npm run build`。`tests/sip-plan-actions.test.mjs` 验证迟到回执、版本请求和翻页定位。检查定投页、补记选择器与清空预览。交易状态记录由 `transaction_status_changes` 统计，补位核对由 `sip_reconciliations` 统计。

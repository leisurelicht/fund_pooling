# 定投实施与验证

[定投设计](sips-design.md)说明职责和数据归属。[定投页面与操作验收](../fund-holdings/implement/05-sips.md)保留各场景的交互细节。

## 入口和代码

| 位置 | 职责 |
|---|---|
| `backend/sips/models.py` | 计划、排期版本、缺汇率记录、期次占用和对账决定 |
| `backend/sips/views.py`、`serializers.py` | 计划查询、创建、状态更新、条款校验与重试 |
| `backend/sips/schedule.py` | 根据历史版本、执行日历和交易记录推导计划进度及下次扣款日期 |
| `backend/sips/deductions.py`、`quota.py` | 校验补记、确定备汇日期、分配与释放期次、判断计划完成 |
| `backend/quote_sync/fx.py` | 读取 `sips.deductions.usd_rate_dates`，合并持仓和快照需求后[同步汇率](../quote-sync/quote-sync-implement.md) |
| `backend/transactions/views/` | 录入、确认、撤销和恢复交易。状态历史由 `transactions.TransactionStatusChange` 统一保存 |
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
2. 在 `backend/` 运行 `uv run python manage.py test sips transactions.tests.test_void transactions.tests.test_integration quote_sync.tests.test_integration data_management snapshots.tests.test_recalculate`。验证物理外键、重复执行、补位、交易状态和清空统计，以及扣款到快照的完整流程。
3. 在 `frontend/` 运行 `npm test` 和 `npm run build`。检查定投页、补记选择器与清空预览。交易状态记录由 `transaction_status_changes` 统计，补位核对由 `sip_reconciliations` 统计。

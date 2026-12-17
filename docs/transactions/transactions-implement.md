# 交易应用与验证

## 入口与职责

| 代码位置 | 职责 |
|---|---|
| `backend/transactions/models.py` | 交易 `Transaction`、状态历史 `TransactionStatusChange`、赎回回单 `RedemptionReceipt`、余量结案 `RedemptionCancellation` |
| `backend/transactions/domain/` | `applications.py` 计算申请与确认日期。`ledger.py` 按日加载交易与成交。`balances.py` 重放份额、成本和成对转移。`ledger_writes.py` 校验每个受影响日期的可用份额和赎回占用 |
| `backend/transactions/views/`、`queries.py`、`serializers.py` | 接收录入和更正，统一流水、详情、回单与 CSV 的成交口径 |
| `backend/sips/` | 生成扣款、占用或释放名额、核对补位。通过交易与状态记录追溯原扣款 |
| `backend/portfolio/domain/position.py` | 根据重放结果计算市值、收益和分组。交易表单的持仓选项复用这项只读查询，写入时另行检查交易历史 |
| `backend/snapshots/` | 根据交易历史和行情计算日结，找出需重算的已有快照。更正交易后由用户确认重算范围 |
| `frontend/src/api/transactions.ts`、`frontend/src/types/transactions.ts` | 交易页、全局记账、资产详情、定投对账和设置导出直接使用交易接口与类型 |

## 接口

登录后访问 `/transactions`。以下路径均以 `/api/transactions/` 开头。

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

1. `sips.0001_initial` 建立计划、排期及缺汇率记录。计划引用个人渠道和共享资产。
2. `transactions.0001_initial` 直接建立四张 `transactions_` 表。交易引用用户、个人渠道、共享资产和可选计划。状态历史、回单、结案均关联原交易。
3. `sips.0002_deduction_history` 建立扣款名额和对账记录。对账记录关联原作废操作及本次实际核对的补位交易。完整安装需要执行全部迁移。

`transactions.0001_initial` 直接声明当前约束。场外申购确认后必须保存确认日和含费确认金额。场外赎回每次成交都写入 `RedemptionReceipt`，交易上的毛额、净款、费用和净值由回单汇总。成交净值不同时，汇总净值留空。任一笔费用未知时，汇总费用也留空。

转出份额为负，转入为正，同组同类型仅能有一笔。PostgreSQL 在事务提交时验证转移两侧和赎回回单，允许分步写入、整组撤销与整本清空。回退时随表移除相应触发器和函数。

`quote_sync.0001_initial` 独立创建用户同步状态，`portfolio` 无数据表。快照保留自身的行情依赖，按账本和日期重算，不为每笔交易另设快照外键。各应用的建表清单见[市场数据实施说明](../market-data/market-data-implement.md)。

## 回归验证

- 在 `backend/` 运行 `uv run python manage.py makemigrations --check --dry-run` 和 `uv run python manage.py spectacular --validate --fail-on-warn --file /dev/null` 检查迁移与接口契约。
- 运行 `uv run python manage.py test transactions sips snapshots portfolio quote_sync channels`。`transactions.tests.test_migration` 核对物理表、外键、内容类型与回退顺序，卸载和重装场景仅使用隔离测试库。
- `transactions.tests.test_integration` 重复生成同一期 500 元扣款，部分确认 400 元、40 份，再跨渠道转移 10 份。验证名额与投入只计一次，两个渠道剩余成本分别为 300 和 100 元。重算最后一日的市值和持有收益应与持仓页一致，重复重算沿用原快照。
- `transactions.tests.test_entry` 和 `transactions.tests.test_transfer` 直接验证数据库约束，覆盖缺失确认金额、回单被单独删除、成交合计错误、转出符号错误、单边修改及撤销。
- 在 `frontend/` 运行 `npm test` 和 `npm run build`。`tests/transactions-api.test.mjs` 校验交易请求路径、方法与版本。`tests/data-actions.test.mjs` 验证导出。在项目根目录执行 `make lint`。

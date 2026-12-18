# 实施文档 2. 数据模型与 Admin

> **本份学什么**：Django Model 的字段类型与约束（`CharField`/`DecimalField`/`ForeignKey`/
> `UniqueConstraint`/`CheckConstraint`）、`on_delete` 策略（`PROTECT` vs `CASCADE` vs `SET_NULL`）、
> Meta 类的 `ordering`/`indexes`/`verbose_name`、`makemigrations` 与 `migrate` 的完整流程、
> `ModelAdmin` 的 `list_display`/`list_filter`/`search_fields`。
>
> 前置知识：了解关系型数据库的基本概念即可。

> 原计划 10/10 步已完成；后续增量见文末 | 对应设计：架构 §三（数据模型）
>
> 当前开发版本按应用直接从空库建表。初始化依赖与验收步骤见[市场数据实施与验证](../../market-data/market-data-implement.md)。

---

## 步 1：创建 app 并注册

**后端**：
1. `market_data` 管理资产、产品规则、价格、汇率和休市日期，`channels` 管理预置与个人渠道，`preferences` 保存账号外观和同步开关，`transactions` 记录交易及回单，`quote_sync` 保存行情同步状态，`sips` 管理定投与对账，`snapshots` 管理快照与历史行情依赖。
2. 核对 `config/settings.py` 的 `INSTALLED_APPS` 已注册上述七个应用和 `portfolio`、`analytics`、`data_management`。后三个应用分别负责持仓查询、收益分析和账本数据管理，均无独立数据表。

**前端**：无。

**验证**：Django 启动不报错。

---

## 步 2：Asset

**后端**：
1. 按架构 §3.2 建 `Asset` 模型：`code CHAR(8) UNIQUE NOT NULL`；`name CHAR(128)`；`type` 枚举（stock/mix/bond/index/qdii/fof/money/other）；`currency` 枚举（CNY/USD，默认 CNY）；`market` 枚举（CN/US，默认 CN）；`is_listed BOOL`；`manager`、`risk_level` 可空；`status` 枚举（normal/liquidated/suspended）；审计字段
2. 约束：`code` 唯一、`code` 与 `name` 非空

**前端**：无。

**验证**：在 Admin 或 shell 中新建一只基金（如 000001），查询正常。

---

## 步 3：AssetPrice

**后端**：
1. 按架构 §3.3：`asset FK PROTECT`；`date DATE`；`kind` 枚举（nav/close/iopv）；`price DECIMAL(12,4)`；`source` 枚举（auto/manual，默认 auto）；审计字段
2. 约束：`(asset, date, kind)` 唯一
3. 索引：唯一索引即查询索引

**前端**：无。

**验证**：插入两条同日同 asset 同 kind 的价格被唯一约束拒绝。

---

## 步 4：FxRate

**后端**：
1. 按架构 §3.4：`date`；`base/quote` 各 3 字符；`rate DECIMAL(18,6)`；`source` 枚举；审计字段
2. 约束：`(base, quote, date)` 唯一

**前端**：无。

**验证**：插入 USD/CNY 的某日汇率，查询正常。

---

## 步 5：Channel 与 UserChannel

1. `Channel` 由管理员维护，名称唯一，类型采用 third_party、bank、broker、direct。
2. `UserChannel` 关联用户，`preset` 可空。绑定平台时名称字段只存个人别名，类型取平台值。私有渠道直接存名称和类型。
3. 限制同一用户重复绑定同一平台，默认渠道每人至多一个，归档渠道不能同时为默认。
4. 交易和定投的 `channel` 外键都指向 `UserChannel`，引用期间禁止删除。
5. `channels.0001_initial` 一次创建两张表，按
   [首版名单](../../../backend/channels/presets/v1.py)写入 31 个平台。
   更新预置平台时，保留原名单，新增版本和数据迁移，并同步更新空目录恢复所用的版本。

`migrate` 或 `flush` 结束后，[渠道应用](../../../backend/channels/apps.py)仅在目录表存在且为空时重新填充。
只要仍有记录，管理员在「渠道管理 → 预置渠道」做的改名、删除和新增都会保留。
**不要用 `flush` 修复目录，它会清空数据库中的业务数据。**

验证同一平台可由不同用户添加，别名、默认与归档状态相互独立。检查交易和定投的物理外键，
以及空库初始化、回退到无渠道表、清空后恢复、并发恢复和保留管理员修改。

---

## 步 6：Transaction

`transactions` 直接建立交易、状态变更、赎回回单和余量结案四张表。详见[交易应用与验证](../../transactions/transactions-implement.md)。

**后端**：
1. 按架构 §3.6 建全部字段：`user`、`asset`、`channel`、`sip_plan`（可空 SET_NULL）、`venue`（exchange/otc）、`transfer_group`（可空）、`trade_date`、`confirm_date`（可空）、`amount`、`fx_rate`、`shares`、`nav`（可空）、`fee`、`realized_gain`（可空）、`status`（pending/confirmed/failed/voided）、`source`（manual/sip）、`client_request_id`（可空）、`notes`
2. 类型枚举：opening_balance / buy / sell / cash_dividend / reinvest_dividend / share_adjustment / transfer_out / transfer_in
3. 约束：`amount >= 0`、`fee >= 0`；转出份额必须为负，转入份额必须为正。其他交易除份额调整外不得为负
4. 唯一：`(user, asset, channel, venue)` × 未撤销的 opening_balance；`(user, client_request_id, type)` × client_request_id 非空
5. 索引：`(user, trade_date)`、`(user, asset, trade_date)`、`(user, status)`。转移使用 `(transfer_group, type)` 条件唯一索引，提交时校验同组两笔的份额、金额、日期、汇率和状态
6. 金额 18,2 / 份额 18,4 / 汇率 18,6 / nav 12,4
7. 待确认场外买入的 `shares` 和 `nav` 可为空。作废时保留空值，确认时要求提供实际份额和净值。
8. 场外赎回申请必须有正的申请份额。成交毛额可以等确认时再填写，作废时保留申请原值。
9. 定投的作废、恢复操作与流水状态变更同事务写入。按操作 ID 区分多次作废，按释放的名额编号记录后续补位。
10. 调度使用因作废释放的名额生成补位时，在同一事务关联原作废操作与补位交易。对账记录关联原作废操作、最终核对的补位交易、用户选择、操作时间及请求幂等键。即使选择「仅补位扣款」，也可在详情追溯本次核对。
11. 场外买入的 `confirmed_amount` 与 `amount` 同精度，确认前留空。全额和部分确认都要写确认日和含费确认金额，实扣与确认金额的差额为应退款。
12. 将交易状态枚举扩充为 pending / confirmed / failed / voided，增加可空日期 `failed_on`。failed 只用于以下两种场外交易，均要求填写失败日期，份额确认日期为空。
    - 已扣款申购整笔失败时，实扣金额为正，确认金额为 0，退款按实扣减确认金额推导。
    - 赎回整笔失败时，要求累计成交为 0，保留正的原申请份额，成交毛额和手续费记 0，成交净值与申购确认金额为空。原申请份额仅用于核对和重放失败日前的占用。
13. 场外赎回每次成交都写入关联原交易的回单明细，字段及精度沿用架构 §3.6。原申请保留申请份额，各次成交单独保存。同一申请内回单请求幂等键唯一。每张回单记录请求指纹和结果版本，重试时重放该次成交结果。分次赎回每次登记回单后，累计成交、已取消、仍待办理三项之和须等于原申请份额。
14. 每张回单都保存必填的 `net_proceeds`（Decimal 18,2，原币）。录入时优先采用平台净款，未填且手续费已知时用毛额减手续费计算。回单和原申请汇总一起写入，提交时核对。
15. 场外赎回申请和回单的 `fee` 可为空。每次成交独立记录费用，费用未知时须填写本次净款。明确填入的 0.00 是有效费用。

**前端**：无。

**验证**：插入各类型交易，约束全部生效；插入两条同类初始持仓被拒。

---

## 步 7：SIPPlan

**后端**：
1. 按架构 §3.7：`user/asset/channel FK`；`amount DECIMAL`；`frequency`（daily/weekly/biweekly/monthly）；`deduction_day`（可空）；`on_non_trading`（postpone/skip，默认 postpone）；`start_date`；`end_type`（unlimited/by_count/by_date）；`end_count/end_date` 可空；`status`（active/paused/ended）；审计字段
2. 索引：`(user, status)`

定投归属 `sips`。计划、创建请求、排期版本和缺汇率记录先于交易建表，扣款名额和对账记录在交易建表后创建。`transactions.TransactionStatusChange` 保存普通流水和定投实扣的状态历史，对账关联具体变更。计划另存可空日期 `last_resumed_on`，仅在从暂停恢复时由服务端写入。首次启用的计划留空，`start_date` 继续用作周期起点。

**前端**：无。

**验证**　每日计划落库为 `deduction_day=null`、`on_non_trading=postpone`。直接创建每日计划或从每周计划切换为每日，都应得到这两个值。每周计划保留原扣款日和跳过策略。

---

## 步 8：DailySnapshot、UserPreferences、QuoteSyncState、TradingHoliday

**后端**：
1. `snapshots.DailySnapshot`：`user FK`；`date`；7 个 CNY 金额字段 + `daily_gain_pct`、`missing_price`、`missing_fx`、`daily_gain_reason`；约束 `(user, date)` 唯一
2. `preferences.UserPreferences` 每位用户至多一条，存储价格和汇率同步开关、主题及涨跌配色。主题有数据库取值约束。
3. `quote_sync.QuoteSyncState` 每位用户至多一条，独立保存上次成功的价格和汇率同步时间以及最近失败清单。时间可空，清单默认为空数组。
4. `market_data.TradingHoliday`：`date UNIQUE`、`name`，保留手工维护的日期。自动排期仍按交易日历与交易所公告判断，当前不读取该表

**前端**：无。

四张表均应可建可查。仅读取偏好与同步状态时，两张表均不应生成默认记录。

---

## 步 9：Admin 注册

**后端**：
1. `market_data`、`channels`、`preferences`、`transactions`、`quote_sync`、`sips` 和 `snapshots` 各自注册后台管理。行情同步状态只读。定投和快照的内部历史、行情依赖由业务流程维护。
2. 交易列表默认按 `trade_date` 倒序
3. Asset 的 `type`/`currency`/`market` 用下拉

**前端**：无。

**验证**：登录 Django Admin，可维护资产与产品规则。价格和汇率仅供查看，实际修改通过行情接口触发快照回补。

---

## 步 10：迁移

**后端**：
1. `uv run python manage.py makemigrations --check --dry-run` 检查模型与迁移一致性。在空 PostgreSQL 库核对[初始化顺序](../../market-data/market-data-implement.md)。
2. `uv run python manage.py migrate`

**前端**：无。

**验证**：`migrate` 无报错，`docker compose exec db psql` 可看到全部业务表。

---

## 新增模型需求

以下模型包含在各自应用的初始迁移中。交易确认接口在 04 步 3 接入，快照行情依赖的写入与回补在 02.5 步 5 接入。

- **产品规则**　支持可选的产品截止时间、确认周期与开放日历。为净值和收盘价分别提供适用的应公布日期规则，包含产品正常披露时差。优先使用产品专属规则，缺少时使用产品类型与市场默认值。通过已有 Asset 后台维护专属规则，按生效日期选用，并保留公告依据。变更后按历史日期重放仍取当时的规则。接入样本时分别核对确认周期和披露日历；初期可用已核实的规则维护样本产品。
- **场外有效申请日**　交易增加可空的 `effective_application_date`。保留既有实扣日和实际确认日，没有可核实的 T 时留空。
- **延期赎回余量取消**　延期余量单独取消时，保存关联原申请的唯一结案记录，含平台取消日、释放份额、请求幂等键。每张成交回单仍须有正成交份额。回放历史占用时按取消日释放，原成交日期及净款始终从成交回单读取。
- **快照待补行情**　为需要补行情的快照记录缺少的资产、价格类型与价格所属日，或币种对与汇率日期。价格暂用旧值也保留依赖，直到重算取得应有价格。区分当日估值缺口与仅前序估值待补导致的收益缺口，供 02.5 步 5 定位回补范围。日结时保存估值依据和逐日收支，补价时按已记录的依赖查找快照。

**迁移验收**　独立安装市场数据可直接维护共享资产。完整安装后，交易、定投与快照价格依赖直接指向共享资产，交易和定投引用个人渠道。回退定投初始迁移会先回退扣款历史和依赖计划的交易表，再移除定投触发器，保留共享资产和个人渠道。重新安装后，计划排期和产品市场变更均可记录。单独回退和重装快照应用时，交易、账号偏好及同步状态保持不变。独立重装偏好应用时，账本最近的同步结果仍可查。独立重装行情同步应用只移除同步状态，不影响偏好、交易、定投、共享报价与快照。

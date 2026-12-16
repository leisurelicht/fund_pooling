# 实施文档 2. 数据模型与 Admin

> **本份学什么**：Django Model 的字段类型与约束（`CharField`/`DecimalField`/`ForeignKey`/
> `UniqueConstraint`/`CheckConstraint`）、`on_delete` 策略（`PROTECT` vs `CASCADE` vs `SET_NULL`）、
> Meta 类的 `ordering`/`indexes`/`verbose_name`、`makemigrations` 与 `migrate` 的完整流程、
> `ModelAdmin` 的 `list_display`/`list_filter`/`search_fields`。
>
> 前置知识：了解关系型数据库的基本概念即可。

> 原计划 10/10 步已完成；后续增量见文末 | 对应设计：架构 §三（数据模型）
>
> 基础模型已建。后续场景在用到新增字段时接入相应迁移，现有模型支持的页面可独立推进。

---

## 步 1：创建 app 并注册

**后端**：
1. 基础应用已建在 `backend/portfolio/`，增量模型和迁移沿用该应用。
2. 核对 `config/settings.py` 的 `INSTALLED_APPS` 已注册 portfolio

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
5. 渠道初始迁移一次创建两张表。首次建库与空目录恢复共用按版本冻结的平台名单，后续变更通过新版本和数据迁移发布。

验证同一平台可由不同用户添加，别名、默认与归档状态相互独立。检查交易和定投的物理外键，
以及空库初始化、回退到无渠道表、清空后恢复、并发恢复和保留管理员修改。

---

## 步 6：Transaction

**后端**：
1. 按架构 §3.6 建全部字段：`user`、`asset`、`channel`、`sip_plan`（可空 SET_NULL）、`venue`（exchange/otc）、`transfer_group`（可空）、`trade_date`、`confirm_date`（可空）、`amount`、`fx_rate`、`shares`、`nav`（可空）、`fee`、`realized_gain`（可空）、`status`（pending/confirmed/failed/voided）、`source`（manual/sip）、`client_request_id`（可空）、`notes`
2. 类型枚举：opening_balance / buy / sell / cash_dividend / reinvest_dividend / share_adjustment / transfer_out / transfer_in
3. 约束：`amount >= 0`、`fee >= 0`；`shares >= 0` 仅 adjustment/transfer_out 可负
4. 唯一：`(user, asset, channel, venue)` × 未撤销的 opening_balance；`(user, client_request_id, type)` × client_request_id 非空
5. 索引：`(user, trade_date)`、`(user, asset, trade_date)`、`(user, status)`、`transfer_group`
6. 金额 18,2 / 份额 18,4 / 汇率 18,6 / nav 12,4
7. 现有迁移将 `shares` 设为非空。第 04 步创建接口前，新增迁移以支持待确认场外买入的未知份额，并保留这类交易作废时的空值。确认场外买入时校验份额和成交净值均已填写。
8. 场外赎回创建时必须有正的申请份额，未知的成交毛额可为空。将此场景纳入交易字段迁移，保留作废流水的原始空值；确认时须有成交金额。
9. 为定投交易追加状态操作记录，保存关联交易、操作前后状态、操作时间。每次作废或恢复与原笔状态变更同事务写入。可以按操作记录 ID 区分同一交易的多次作废。已有作废流水优先根据可核实的原状态迁移，无法确定原状态的历史流水保留原样。
10. 调度使用因作废释放的名额生成补位时，在同一事务关联原作废操作与补位交易。对账记录关联这对流水、用户选择、操作时间及请求幂等键。即使选择「仅补位扣款」，也可在详情追溯本次核对。
11. 为场外买入新增可空金额 `confirmed_amount`（与 `amount` 同精度）。迁移时，已有已确认场外买入按全额确认回填，待确认记录留空。历史已确认记录读取时也兼容空值，按实扣金额计算。收费包含在确认金额内，应退金额由两者之差推导。
12. 将交易状态枚举扩充为 pending / confirmed / failed / voided，增加可空日期 `failed_on`。failed 只用于以下两种场外交易，均要求填写失败日期，份额确认日期为空。旧记录保留原状态。
    - 已扣款申购整笔失败时，实扣金额为正，确认金额为 0，退款按实扣减确认金额推导。
    - 赎回整笔失败时，要求累计成交为 0，保留正的原申请份额，成交毛额和手续费记 0，成交净值与申购确认金额为空。原申请份额仅用于核对和重放失败日前的占用。
13. 为分次赎回增加关联原交易的回单明细，字段及精度沿用架构 §3.6。原申请保留申请份额，各次成交单独保存。同一申请内回单请求幂等键唯一。没有明细的历史全额赎回继续按原交易重放。分次赎回每次登记回单后，累计成交、已取消、仍待办理三项之和须等于原申请份额。
14. 在交易及分次赎回回单上增加可空的 `net_proceeds`（Decimal 18,2，原币）。每笔新成交保存其确认净款，保留毛额和手续费。旧成交取已有毛额减手续费，仅在净款为空时回退。分次赎回由回单汇总，原申请仅作关联。
15. 迁移交易及分次赎回回单的 `fee` 字段，使场外赎回可以保存 null。新申请未填费用时留空，每次成交的费用独立记录。费用为空的成交必须有本次净款，明确填入的 0.00 是有效费用。迁移保留历史已记录的费用值和其他类型原有的零默认值。

**前端**：无。

**验证**：插入各类型交易，约束全部生效；插入两条同类初始持仓被拒。

---

## 步 7：SIPPlan

**后端**：
1. 按架构 §3.7：`user/asset/channel FK`；`amount DECIMAL`；`frequency`（daily/weekly/biweekly/monthly）；`deduction_day`（可空）；`on_non_trading`（postpone/skip，默认 postpone）；`start_date`；`end_type`（unlimited/by_count/by_date）；`end_count/end_date` 可空；`status`（active/paused/ended）；审计字段
2. 索引：`(user, status)`

定投计划另存可空日期 `last_resumed_on`，仅在从暂停恢复时由服务端写入。首次启用的计划留空，`start_date` 继续用作周期起点。

**前端**：无。

**验证**　每日计划落库为 `deduction_day=null`、`on_non_trading=postpone`。将每周跳过的计划切换为每日，或把已有每日计划从 0002 迁移到 0003，均应得到这两个值。每周计划保留原扣款日和跳过策略。

---

## 步 8：DailySnapshot、UserSettings、TradingHoliday

**后端**：
1. `DailySnapshot`：`user FK`；`date`；7 个 CNY 金额字段 + `daily_gain_pct`、`missing_price`、`missing_fx`、`daily_gain_reason`；约束 `(user, date)` 唯一
2. `UserSettings`：`user OneToOne`；`price_sync_enabled BOOL`、`fx_sync_enabled BOOL`、`price_synced_at/fx_synced_at` 可空、`last_sync_failures JSON` 可空
3. `TradingHoliday`：`date UNIQUE`、`name`，用于需要手动覆盖的节假日

**前端**：无。

**验证**：三张表可建可查。

---

## 步 9：Admin 注册

**后端**：
1. `portfolio/admin.py`：注册全部模型，每张表 `list_display` 包含关键字段，`list_filter` 按用户/资产/状态/类型，`search_fields` 按名称/代码
2. 交易列表默认按 `trade_date` 倒序
3. Asset 的 `type`/`currency`/`market` 用下拉

**前端**：无。

**验证**：登录 Django Admin，可在后台操作所有模型，无需手写 SQL。

---

## 步 10：迁移

**后端**：
1. `uv run python manage.py makemigrations portfolio`
2. `uv run python manage.py migrate`

**前端**：无。

**验证**：`migrate` 无报错，`docker compose exec db psql` 可看到全部业务表。

---

## 新增模型需求

以下四项模型增量已随 0004 迁移完成。交易确认接口在 04 步 3 接入，快照行情依赖的写入与回补在 02.5 步 5 接入。

- **产品规则**　增量迁移支持可选的产品截止时间、确认周期与开放日历。为净值和收盘价分别提供适用的应公布日期规则，包含产品正常披露时差。旧资产沿用既有产品类型与市场默认值，产品专属规则优先。通过已有 Asset 后台维护专属规则，按生效日期选用，并保留公告依据。变更后按历史日期重放仍取当时的规则。接入样本时分别核对确认周期和披露日历；初期可用已核实的规则维护样本产品。
- **场外有效申请日**　交易增加可空的 `effective_application_date`。保留既有实扣日和实际确认日，旧流水没有可核实的 T 时留空。
- **延期赎回余量取消**　延期余量单独取消时，保存关联原申请的唯一结案记录，含平台取消日、释放份额、请求幂等键。每张成交回单仍须有正成交份额。回放历史占用时按取消日释放，原成交日期及净款始终从成交回单读取。
- **快照待补行情**　为需要补行情的快照记录缺少的资产、价格类型与价格所属日，或币种对与汇率日期。价格暂用旧值也保留依赖，直到重算取得应有价格。区分当日估值缺口与仅前序估值待补导致的收益缺口，供 02.5 步 5 定位回补范围。已有快照保留原值；旧的缺数快照在回补时按历史流水还原依赖。

**迁移验收**　PostgreSQL 空库已从 0001 迁移至 0004。另将含待确认申购、已确认赎回、成交回单及快照的 0003 测试账本复制到独立数据库，再升级副本。逐字段核对后，旧记录保持原值，两笔旧交易的有效申请日均为空。

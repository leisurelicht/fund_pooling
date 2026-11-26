# 实施文档 4. 交易页

> **本份学什么**：DRF 的 `CreateAPIView`/`UpdateAPIView`/`DestroyAPIView`、
> 自定义 action（`confirm`/`void`）、Serializer 的 `create`/`update` 覆写、
> Vue 的 `v-if`/`v-for` 条件渲染、`<Teleport>` 做模态浮层、
> 表单的状态机（按交易类型切换字段）、`watch` 监听 prop 变化、
> `client_request_id` 幂等键模式。
>
> 前置知识：03-overview 的总览页已完成，资产搜索与渠道 API 已可用。

> 前置依赖：已完成 02-models 与 02.5-shared-infra（渠道 API、资产搜索 API）。
> 渠道下拉与资产搜索在此文档已可用，无需 mock。

> 状态：待实施 | 对应设计：§四（交易页）、架构 §3.6/4.4/4.5/5.4/5.4.1/5.5
>
> 每一步「后端→前端」可独立交付。交易页的状态机（pending → confirmed / voided）是全文核心约束，所有接口与交互必须严格遵守。

---

## 步 1：创建交易接口

**后端**：
1. `views.py` 加 `TransactionCreateView`（`POST /api/transactions/`）：接收 `asset_code`、`channel_id`、`venue`（exchange/otc）、`type`、`trade_date`、`amount`；可选字段 `shares`、`nav`、`fee`（默认 0）、`fx_rate`、`notes`、`sip_plan_id`、`client_request_id`；仅 `opening_balance` 额外接收 `realized_gain`（CNY，可空）
2. 各类型字段校验：
   - `opening_balance`：amount、shares 必填；nav 禁止；同一 `(user, asset, channel, venue)` 仅一条未撤销，重复返回 409
   - `buy` / `sell`：amount、shares 二选一（任一必填，另一个由 nav 反算）；nav 可选；场外（venue=otc）初始状态 `pending`，场内（venue=exchange）初始状态 `confirmed`
   - `cash_dividend`：amount 必填，shares 恒为 0，nav 禁止
   - `reinvest_dividend`：amount、shares、nav 三者必填
   - `share_adjustment`：shares 必填（可为负），amount 恒为 0，nav 禁止
   - `transfer_out` / `transfer_in`：禁止通过此端点创建（用步 6 的 `/transfer/` 端点）
3. `fx_rate`：CNY 资产恒为 1；外币资产必填，缺汇率返回 400（"请填写成交汇率"）
4. 场外买入的 `shares` 与 `nav` 可为 null，确认时再补；`fee` 默认 0
5. `client_request_id` 幂等：同一用户内 `(user, client_request_id, type)` 唯一；重复提交返回首次创建的对象（200），不报错
6. 返回新建的交易行对象（含 `id`、`venue`、`currency`、`fx_rate`、`status`、`source`、`transfer_group`）

**前端**：
1. `api/portfolio.ts` 加 `createTransaction(data): Promise<Transaction>`
2. `composables/useRecordEntry.ts` 封装记一笔浮层状态：`show`、`type`、表单数据、`submit`、`reset`
3. 改造 `components/overview/RecordEntry.vue`（03 步 6 的骨架）：类型下拉切换时动态显示/隐藏字段
4. 类型 `buy` / `sell`：显示资产搜索、场所（单选框）、渠道下拉、金额（含费）、份额、价格、手续费、日期、备注；场外选中时份额与价格标注「可留空，确认时再填」；场内选中时份额与价格必填；金额与份额选填一个（另一个由 nav 反算并显示灰色预览）；外币资产多一个「成交汇率」（默认取当日汇率，可改）
5. 类型 `cash_dividend`：只显示资产、渠道、金额、日期、备注
6. 类型 `reinvest_dividend`：资产、渠道、金额、份额、价格、日期、备注
7. 类型 `share_adjustment`：资产、渠道、份额（可为负，标注"增加正、减少负"）、日期、备注；不显示金额和价格
8. 类型 `opening_balance`：资产、场所、渠道、日期、份额、累计成本（原币金额）、汇率（仅外币显示，默认当日）、历史已实现收益（CNY，可空）
9. 类型 `transfer_out` / `transfer_in`：不可选，提示「转移请用转移功能」并跳转到转移表单（步 6）
10. 提交前 `client_request_id` 在打开浮层时生成（`crypto.randomUUID()`），失败重试复用同一个
11. 浮层关闭时调 `reset()`；提交成功后关闭浮层并刷新交易列表

**验证**：各类型创建一笔后 curl 查到正确的 status（场外 pending、场内 confirmed）；外币无汇率提交返回 400；同一 client_request_id 重复 POST 只创建一条。

---

## 步 2：交易列表接口

**后端**：
1. `views.py` 加 `TransactionListView`（`GET /api/transactions/`）：分页、筛选、排序
2. 筛选参数：`status`（pending/confirmed/voided）、`asset_code`、`channel_id`、`type`、`source`（manual/sip）、`venue`、`date_from` / `date_to`（trade_date 区间）
3. 排序白名单：`trade_date`、`amount`；默认 `-trade_date`
4. 返回标准 `Paginated` 结构（`count`、`next`、`previous`、`results`），每页默认 20 条，上限 100
5. 每行字段按契约 §5.5：`id`、`asset_code`、`asset_name`、`channel_id`、`channel_name`、`venue`、`type`、`trade_date`、`confirm_date`、`amount`、`fx_rate`、`shares`、`nav`、`fee`、`status`、`source`、`transfer_group`、`sip_plan_id`、`realized_gain`（仅 opening_balance 有值）、`notes`；金额/份额/价格/手续费均为字符串
6. `venue` 返回 `exchange` / `otc`，前端映射为胶囊标签
7. 按 `user` 强制过滤；`voided` 也返回（保留审计）

**前端**：
1. `api/portfolio.ts` 加 `fetchTransactions(params): Promise<TransactionsResponse>`
2. `composables/useTransactions.ts` 封装：分页、筛选、排序状态，`watch` 筛选变化自动重新请求
3. `views/TransactionsView.vue` 实现完整交易页：
   - 上方待确认区（步 5 实现，本步先留 `v-if="false"` 占位）
   - 筛选工具栏：类型筛选（全部/买入/卖出/现金分红/红利再投/份额调整/转移/初始持仓）+ 来源筛选（全部/定投/手动）+ 日期区间选择器
   - 流水表（标准 `<table>`）：日期、资产、类型、场所、渠道、金额、份额、价格、手续费、状态、操作
   - 操作列逻辑：`pending` + `source=manual` 显示 [修改] [删除] [确认]；`pending` + `source=sip` 显示 [作废] [确认]；`confirmed` 显示 [撤销]；`voided` 无操作
   - 状态列用胶囊标签：pending=提示色、confirmed=主色、voided=次要色
   - 场所列用浅色胶囊标签（场内/场外），与总览持仓表一致
   - 分页控件：底部「‹ 1 2 3 … 7 › 每页 20 条」
   - 筛选条件写进 URL query 参数（`?type=buy&source=sip&date_from=2026-01-01`），刷新和返回都保留

**验证**：`?type=buy` 只显示买入；`?source=sip` 只显示定投来源；翻页后条数不变；URL 参数与筛选工具栏双向同步。

---

## 步 3：确认接口

**后端**：
1. `views.py` 加 `TransactionConfirmView`（`POST /api/transactions/{id}/confirm/`）
2. 请求体可空：`shares`、`nav`、`fee` 均可选（null 时沿用交易当前值）
3. `confirm_date` 由服务端取请求当天的自然日写入，不接受前端传值
4. 幂等：已确认的交易重复调用返回 200 + 当前状态，不报错、不重复写
5. 仅 `pending` 可确认：已 `voided` 或已 `confirmed` 返回 400（"该交易无法确认"）
6. 确认后该交易计入后续持仓重放与快照计算
7. 返回更新后的交易行

**前端**：
1. `api/portfolio.ts` 加 `confirmTransaction(id, data?): Promise<Transaction>`
2. 创建 `components/transactions/ConfirmDialog.vue`：Teleport to body、遮罩 + 白色面板
3. 弹窗内容：头部显示交易摘要（资产名称 · 渠道 · 类型 · 金额）；三个可编辑字段（份额、净值、手续费），预填当前交易值（或 null）；灰色参考区显示定投计划估算值或用户上次填写值（仅作提示，不限制修改）
4. 份额与净值均空时允许确认（仅转 confirmed，后续仍可补）；已有值时允许覆盖
5. 提交按钮 + 取消按钮；提交中 loading 态，成功后关闭弹窗并刷新待确认区与流水表
6. 已确认交易不弹出此弹窗（操作列无「确认」按钮）

**验证**：双击确认按钮发两次请求，两次都返回 200，状态不变；confirm_date 为服务端当天日期，不受前端传值影响。

---

## 步 4：撤销接口

**后端**：
1. `views.py` 加 `TransactionVoidView`（`POST /api/transactions/{id}/void/`）
2. 幂等：已撤销的交易重复调用返回 200 + 当前状态，不报错
3. 仅 `pending` 或 `confirmed` 可撤销；`voided` 返回 200 直接返回（不报错）
4. 转移连带：`transfer_group` 非空时，撤销当前这笔须在同一事务内同时撤销同 group 的另一笔；请求只发一侧的 id，服务端查出另一侧一并处理。如果另一侧已撤销，当前侧照常撤销（不因对侧已 voided 而失败）
5. 撤销后该交易不计入持仓重放、快照、累计已投
6. `source=sip` 且 `status=pending` 的定投交易撤销后变为 `voided`，保留记录用于 `(sip_plan, trade_date)` 判重
7. 返回更新后的交易行（转移时间返回两笔）

**前端**：
1. `api/portfolio.ts` 加 `voidTransaction(id): Promise<Transaction | Transaction[]>`
2. 流水表操作列「撤销」按钮：点击弹出确认
   - 普通交易：「确认撤销该笔交易？撤销后不再计入持仓与收益」
   - `transfer_group` 非空：「将同时撤销转出与转入两笔交易。撤销后两边份额与成本归零」+ 列出对侧摘要（资产、渠道、场所、份额）
3. 确认后调接口；转移的返回两笔，前端同时更新两行的状态为 voided
4. 撤销成功后刷新待确认区与流水表

**验证**：撤销一笔转移的转出侧，转入侧也被撤销；对已撤销的交易再点撤销，返回 200 无红色错误。

---

## 步 5：待确认区接口与前端

**后端**：
1. 复用 `TransactionListView`（`GET /api/transactions/?status=pending`）：独立分页，支持 `page`、`page_size`，默认每页 5 条
2. 筛选支持 `source`（定投待确认 vs 手动待确认分开显示）、`asset_code`
3. 排序默认 `-trade_date`（最新待确认在最前）
4. 返回标准分页结构，前端仅用 `results`

**前端**：
1. `api/portfolio.ts` 加 `fetchPending(params): Promise<TransactionsResponse>`，`page_size` 默认 5
2. 在 `TransactionsView.vue` 上方实现待确认区：
   - 独立请求，不随流水翻页变化
   - 最多显示 5 条（当前页全部），超出 5 条底部显示「还有 N 条待确认」并可展开下一页
   - 每行：日期、资产、类型胶囊标签（定投买入 / 手动买入 等）、场所胶囊标签、金额、份额（待定时显示「份额待定」）、操作按钮
   - 操作列：`source=sip` 只有 [作废] 和 [确认]；`source=manual` + 场内 有 [修改] [删除] [确认]；`source=manual` + 场外 有 [修改] [删除] [确认]
   - 定投行只能作废或确认，不能修改也不能删除——改 trade_date 或删掉都会让 `(sip_plan, trade_date)` 判重失效
   - 确认复用步 3 的 `ConfirmDialog`；作废复用步 4 的撤销确认（普通版，无需转移连带提示）
   - 待确认区空时不显示，不占高度（不要空状态块——流水表本身已经有空状态）

3. 待确认区与流水表之间用 1px 浅分割线分隔

**验证**：待确认区显示与流水表独立翻页；定投来源的行没有「修改」「删除」按钮；确认一笔后该行消失（移入流水表）。

---

## 步 6：Transfer 接口与前端转移表单

**后端**：
1. `views.py` 加 `TransferCreateView`（`POST /api/transactions/transfer/`）
2. 请求体：`asset_code`、`from_channel_id`、`from_venue`、`to_channel_id`、`to_venue`、`shares`、`trade_date`；`fee` 可空（默认 0）、`client_request_id` 可选
3. 校验：
   - 转出与转入必须是两个不同的持仓行（同一 `(asset, channel, venue)` 同侧转移拒绝，返回 400）
   - 转出份额 ≤ 该持仓可用份额（已确认份额 − 同一行未撤销的待确认卖出份额），超限返回 400（"可用份额不足"）
   - `from_channel_id` 必须属于当前用户，`to_channel_id` 同理
   - `to_venue` 与 `from_venue` 可以不同（场外转场内）
4. `fx_rate` 与 `amount`（结转成本）由服务端按转出来源持仓的摊薄单价计算：
   - `amount = shares × 原币摊薄单价`（即 transfer_out.amount = transfer_in.amount）
   - `fx_rate` = 来源持仓的 CNY 成本加权汇率（见架构 §3.6 转移部分）
5. 在同一个数据库事务内一次创建两笔：
   - `transfer_out`：`type=transfer_out`，`amount=结转成本`，`shares=-shares`（负值），`venue=from_venue`，`channel=from_channel`，`status=confirmed`
   - `transfer_in`：`type=transfer_in`，`amount=结转成本`，`shares=+shares`（正值），`venue=to_venue`，`channel=to_channel`，`status=confirmed`
   - 两笔共享同一个 `transfer_group`（UUID），共用同一个 `client_request_id`（按 `user + client_request_id + type` 唯一，因两笔 type 不同，都能落库）
6. `fee`（转托管费）记在 `transfer_out` 上：它计入已实现收益（负项），不进成本
7. 幂等：同一 `client_request_id` 重复提交返回首次创建的两笔（200）
8. 返回两笔交易行数组

**前端**：
1. `api/portfolio.ts` 加 `createTransfer(data): Promise<Transaction[]>`
2. 创建 `components/transactions/TransferForm.vue`：Teleport to body，遮罩 + 白色面板
3. 表单字段：
   - 资产搜索（必填）
   - 转出渠道 + 场所（两个下拉，字段联动：渠道选中后场所自动带入该渠道下对应资产的 venue；同一资产多 venue 时列出两个选项）
   - 转入渠道 + 场所（同上；转入不能与转出完全相同——相同 `(channel, venue)` 拒绝提交）
   - 份额（必填，正整数）
   - 结转成本（只读灰色文本框，由服务端返回的摊薄成本显示，此处先留空并在提交后展示——或改为"填份额后点「预估」调接口计算"；一期先显示占位"提交后由系统计算"）
   - 日期（必填，默认今天）
   - 转托管费（可选，默认 0）
4. 提交时调 `createTransfer`；成功后关闭表单并刷新待确认区与流水表
5. 入口：在 `RecordEntry.vue` 类型切换中选择「转移」时，隐藏普通表单，显示 `TransferForm` 或跳转到独立浮层
6. 提交前生成 `client_request_id`，失败重试复用

**验证**：转移一笔 500 份额，转出行 shares = −500、转入行 shares = +500，同一个 transfer_group；转到同一 `(channel, venue)` 返回 400；超份额转出返回 400。

---

## 步 7：交易详情与 PATCH/DELETE 端点

**后端**：
1. `views.py` 加 `TransactionDetailView`（`GET /api/transactions/{id}/`）：返回单笔交易的完整字段（含 `venue`、`currency`、`fx_rate`、`transfer_group`、`sip_plan_id`、`source`、`realized_gain`、`notes`）；不属于当前用户的返回 404
2. 加 `TransactionUpdateView`（`PATCH /api/transactions/{id}/`）：
   - 仅 `status=pending` 且 `source=manual`（非定投来源）可修改
   - `source=sip` + `pending` 返回 409（"定投生成的待确认交易不能修改"）
   - `confirmed` 返回 409（"已确认交易不能修改，请撤销后重录"）
   - `voided` 返回 409
   - 可改字段：`amount`、`shares`、`nav`、`fee`、`fx_rate`、`trade_date`、`venue`、`notes`；`type` 不可改；`asset` 与 `channel` 不可改
3. 加 `TransactionDeleteView`（`DELETE /api/transactions/{id}/`）：
   - 仅 `status=pending` 且 `source=manual` 可删除
   - `source=sip` 返回 409（"定投生成的待确认交易只能作废，不能删除"）
   - `confirmed` 返回 409（"已确认交易只能撤销，不能删除"）
   - 删除为物理删除（不同于 voided 的保留审计）；仅作为录入错误时的快速修正
4. 所有端点校验 `user` 归属

**前端**：
1. `api/portfolio.ts` 加：
   - `fetchTransaction(id): Promise<Transaction>`
   - `updateTransaction(id, data): Promise<Transaction>`
   - `deleteTransaction(id): Promise<void>`
2. 创建 `components/transactions/EditDialog.vue`：点「修改」弹出，字段与创建表单相同（不含类型/资产/渠道切换），预填当前值；提交调 `PATCH`，成功后刷新列表
3. 删除逻辑：流水表操作列「删除」按钮点击弹出确认「删除后无法恢复，确定删除？」，确认后调 `DELETE`；成功后刷新列表
4. 交易详情页：预留路由 `/transactions/{id}`（一期可不做独立页面，`PATCH` 与 `DELETE` 都在浮层中完成；如后续需要详情页，用 `fetchTransaction` 获取数据渲染）

**验证**：PATCH 改金额后列表刷新正确；对 `source=sip` 的 PATCH/DELETE 返回 409；对 `confirmed` 的 DELETE 返回 409；手动 pending 删除后该行从列表消失。

---
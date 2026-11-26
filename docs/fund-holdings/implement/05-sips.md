# 实施文档 5. 定投页

> **本份学什么**：复杂业务规则的纯函数实现（排期推导、顺延/跳过策略）、
> DRF 的 `ModelViewSet`（如果选用）或继续 `APIView`、
> Vue 的卡片网格布局 (`grid-template-columns: repeat(auto-fill, ...)`)、
> 条件表单（选「每日」隐藏「扣款日」和「策略」）、
> 管理命令的参数解析 (`add_argument`) 与幂等重跑模式。
>
> 前置知识：04-transactions 的交易接口已可用，02.5 的交易日历已可用。

> 前置依赖：已完成 02-models、02.5-shared-infra（资产搜索、渠道 API、交易日历）。
> 日历模块在此文档已可用，按 `is_trading_day(market, date)` 调用。

> 状态：待实施 | 对应设计：§五（定投）、架构 §3.7/3.12/5.4/5.5
>
> 定投是交易录入的主要来源。每一步后端与前端配对，可独立验证。

---

## 步 1：定投列表接口

**后端**：
1. `views.py` 加 `SIPPlanListView`（GET），序列化返回分页列表，含推导字段
2. 每行字段按架构 §5.5：`id`、`asset_code` / `asset_name`、`channel_id` / `channel_name`、`amount`、`frequency`、`deduction_day`、`on_non_trading`、`start_date`、`end_type` / `end_count` / `end_date`、`status`
3. 推导字段（不落库）：
   - `next_deduction_date`：从 start_date + 周期 + 交易日历推导下一次扣款日；已结束的计划返回 null
   - `total_invested`：∑ 该计划生成且已确认的 buy 交易的 amount，字符串
   - `due_unconfirmed`：该计划生成且仍为 pending 且（confirm_date 已过今天，或 confirm_date 为空时 trade_date + 1 天 < 今日 00:00（严格小于））的笔数，整数
   - `last_skip_reason`：最近一期未执行的原因（如 `overseas_holiday`、`postpone_exceeded`），可返回 null
4. 默认按 `status` 排序（active 在前），同状态按 `next_deduction_date` 升序
5. 路由：`/api/sip-plans/`（GET）

**前端**：
1. `api/portfolio.ts` 加 `fetchSIPPlans(): Promise<SIPPlan[]>`
2. `composables/useSIPPlans.ts` 封装，进入页面时拉取
3. 布局：卡片网格（minmax 自适应），每张卡片固定四行（见步 2）

**验证**：用 curl 调 `/api/sip-plans/`，返回列表含推导字段；无计划时空数组、不报错。

---

## 步 2：计划卡片

**后端**：已由步 1 提供。

**前端**：
1. 创建 `components/sips/SIPPlanCard.vue`，每张卡片固定四行、1px 浅灰边框、白底、圆角 12–14
2. 卡片四行：
   - **第一行**：基金名称（15px 600）+ 渠道名（胶囊标签，次要色）
   - **第二行**：`每期 ¥{amount} · {周期文案}`——每日 / 每周{N} / 双周 / 每月 N 日
   - **第三行**：`下次 {next_deduction_date 或 "—"} · 累计 ¥{total_invested}`——日期格式 MM-DD
   - **第四行**：状态胶囊（见步 4）+ 操作按钮行（见步 4）
3. 周期文案映射：`daily`→「每日」、`weekly`→「每周{周几中文}」、`biweekly`→「双周{周几中文}」、`monthly`→「每月{deduction_day}日」
4. 周几中文：1→一、…、7→日
5. 无计划时显示空状态：「暂无定投计划」+「新建计划」按钮

**验证**：三种周期的卡片文案正确；每日定投显示「每日」；累计已投为已确认交易金额合计。

---

## 步 3：新建/编辑计划的请求体与浮层

**后端**：
1. `views.py` 加 `SIPPlanCreateView`（POST），校验规则：
   - `asset_code`：必须存在且 status != liquidated
   - `channel_id`：必须属于当前用户且未归档
   - `amount > 0`
   - `frequency` in `[daily, weekly, biweekly, monthly]`
   - `deduction_day`：daily 时可为空或 null；weekly/biweekly 时 1–7；monthly 时 1–28
   - `on_non_trading` 默认 `postpone`，取值 `postpone` / `skip`；daily 时忽略（请求传了也存为 null）
   - `start_date`：不可早于 2000-01-01
   - `end_type` in `[unlimited, by_count, by_date]`
   - `end_count`：`end_type=by_count` 时必填、正整数
   - `end_date`：`end_type=by_date` 时必填、不早于 start_date
2. `views.py` 加 `SIPPlanUpdateView`（PATCH），允许修改：`amount`、`frequency`、`deduction_day`、`on_non_trading`、`end_type` / `end_count` / `end_date`；`asset_code` 与 `channel_id` 不可改（修改需删了重建）
3. 路由：`/api/sip-plans/`（POST）、`/api/sip-plans/{id}/`（PATCH）
4. 请求体格式按架构 §5.4.1：`asset_code`、`channel_id`、`amount`、`frequency`、`deduction_day`、`on_non_trading`、`start_date`、`end_type`、`end_count` / `end_date`

**前端**：
1. 创建 `components/sips/SIPPlanForm.vue`：浮层（Teleport to body，遮罩 + 白色面板）
2. 表单字段（按架构 §五设计）：
   - 资产搜索（`<select>` + 搜索，显示 code + name）
   - 渠道下拉（仅当前用户未归档渠道）
   - 每期金额（数字输入，标注币种）
   - 周期选择（四选一：每日 / 每周 / 双周 / 每月）
   - 扣款日：每周/双周选周几（下拉 7 选 1）；每月选 1–28 日（下拉）；**周期选「每日」时隐藏此项**
   - 遇非交易日：顺延 / 跳过 二选一，默认顺延；**周期选「每日」时隐藏此项**
   - 起始日（日期选择器）
   - 结束条件（三选一：不限 / 按次数 / 到某日）；按次数时显示次数输入；到某日时显示日期选择
3. 编辑时预填已有数据；`asset_code` 与 `channel_id` 只读灰显
4. 提交时走 `POST /api/sip-plans/`（新建）或 `PATCH /api/sip-plans/{id}/`（编辑）
5. 成功后关闭浮层并刷新列表
6. 表单校验：金额 > 0、起始日合理、结束条件字段配套完整；前端校验先行，服务端校验再报错

**验证**：周期切「每日」时扣款日与策略隐藏；切回「每周」时恢复显示。提交后卡片出现新计划。编辑时资产与渠道灰显不可改。

---

## 步 4：暂停/恢复/结束的 PATCH 与操作按钮

**后端**：
1. `SIPPlanUpdateView`（PATCH）支持修改 `status`：
   - `active → paused`：暂停计划，不生成后续待确认交易
   - `paused → active`：恢复计划，从暂停点起按周期重新计算下次扣款日
   - `active/paused → ended`：结束计划（终态），不可逆，不生成后续待确认交易，不再显示在活跃列表
   - `ended`：拒绝任何 status 修改（已经是终态）
2. 暂停与恢复不改变 `start_date`，不影响已生成的待确认交易
3. 结束计划后 `next_deduction_date` 返回 null
4. 暂停/恢复/结束的 PATCH 与编辑共用同一个端点，语义由请求体 `status` 字段区分

**前端**：
1. 卡片第四行操作按钮根据 `status` 切换：
   - `active`：显示 `[暂停] [修改] [结束]`
   - `paused`：显示 `[恢复] [修改] [结束]`
   - `ended`：只显示状态标签「已结束」，按钮全部隐藏；卡片整体降低不透明度或置灰
2. 暂停、恢复、结束调用 `PATCH /api/sip-plans/{id}/`，body 只传 `{ status: "paused" }` 等
3. 状态胶囊标签：
   - `active`：绿色（或主色）胶囊「● 进行中」
   - `paused`：黄色/橙色胶囊「● 已暂停」
   - `ended`：灰色胶囊「已结束」（无圆点，因为不是活跃态）
4. 操作后即时刷新卡片而不重新拉取全量列表——本地更新该计划的 status

**验证**：active 计划点「暂停」变 paused，按钮变为恢复/修改/结束；paused 点「恢复」变回 active；点「结束」后卡片置灰、无按钮。ended 计划 PATCH status 返回 400。

---

## 步 5：卡片推导字段与期次状态标注

**后端**：推导字段已在步 1 提供；期次状态由服务端在推导 `next_deduction_date` 时一并计算。

**前端**：
1. 第三行「下次」列：`next_deduction_date` 格式化为 `MM-DD`；null 时显示「—」
2. 第三行「累计」列：`total_invested` 格式化（千分位、两位小数）；0 时显示 `¥0.00`
3. 状态行右侧标注本期处理（由 `last_skip_reason` 或前端结合推算）：
   - 顺延：在状态胶囊右侧显示灰色文字「顺延至 MM-DD」——由服务端顺延时 next_deduction_date 已自动调整
   - 跳过：显示「本期跳过」
   - 未执行（顺延跨周期）：显示「本期未执行」——服务端在顺延超过下一期原定扣款日时丢弃该期，`last_skip_reason = "postpone_exceeded"`
   - 海外休市跳过：显示「本期跳过（海外休市）」——`last_skip_reason = "overseas_holiday"`
   - daily 频率不显示任何期次标注（天然没有「非交易日」问题）
4. 到期未确认全局提示：
   - 列表顶部，当任一计划 `due_unconfirmed > 0` 时显示黄色提示条：
     「⚠ N 个计划有到期未确认的交易」
   - 点击提示条可收起
   - 各卡片第一行右侧用小字/图标标注该计划有几笔未确认
5. `due_unconfirmed` 的计数规则：该计划生成的 pending 交易，其 `confirm_date`（或 `trade_date + 1`）早于今天且尚未确认

**验证**：
- 月投计划遇非交易日顺延：卡片显示「顺延至 12-14」，next_deduction_date 为 12-14
- 计划遇春节整周休市（顺延跨周期）：卡片显示「本期未执行」
- 计划有 2 笔 pending 且确认日已过：顶部黄条显示「2 个计划有到期未确认的交易」
- daily 定投：卡片无期次标注

---

## 步 6：定投生成调度（后端专项）

**后端**：
1. 调度入口：每日定时任务（crontab 或管理命令），无前端
2. 遍历所有 `status=active` 的 SIPPlan，判断当日是否为该计划的扣款日
3. 扣款日判定规则：
   - `daily`：当日是否为交易日（中国 + 资产标的市场同时开市）；是则生成
   - `weekly / biweekly / monthly`：按 start_date + 周期锚点计算原定扣款日，若当日等于原定扣款日 → 下一步；否则跳过
4. 原定扣款日当日为交易日 → 直接生成 Transaction（source=sip, type=buy, venue=otc, status=pending, amount=计划金额）
5. 原定扣款日当日非交易日：
   - `on_non_trading = postpone`：向后扫描，取第一个「中国 + 资产市场」都开市的交易日；若该日早于下一期原定扣款日，在**该日**生成交易（trade_date=实际交易日）；若超过下一期原定扣款日，则丢弃该期，记录 `last_skip_reason = "postpone_exceeded"`
   - `on_non_trading = skip`：本期不生成，不占期数，记录 `last_skip_reason = "overseas_holiday"` 或根据休市方给出原因
6. 判重：同一 `(sip_plan, trade_date)` 只生成一次——通过查询该计划下已有 Transaction（含 voided）判断
7. `by_count` 结束判定：只计已生成（含顺延）的期次；被 skip 或 postpone_exceeded 的期次不占期数
8. `by_date` 结束判定：扣款日不早于 end_date 时不再生成，计划自动标记 ended
9. 生成时的 `amount` 取计划当前金额；`shares` 与 `nav` 留空，等用户确认时填写
10. `fx_rate` 必须取到交易日汇率（取最近可用）；取不到时该期待确认交易不生成，`last_skip_reason="fx_unavailable"`，与架构「外币交易 fx_rate 必须非空」对齐

**前端**：无直接操作，但一期仅 crontab 自动调度，不提供手动触发入口（后续可扩展）。

**验证**：手动触发调度后，应生成的计划出现新的 pending 交易；同时被 skip 的计划不生成；end_count 达限的计划自动 ended。

---

## 步 7：交易日历超出覆盖年份提示

**后端**：
1. 中国交易日历数据包覆盖至 2027 年；超出时退回「仅按工作日判断」
2. 此时 `is_trading_day(CN, date)` 内部降级，但返回一个标志位供前端提示

**前端**：
1. 定投页顶部，当日历数据超出覆盖年份（当前日期 > 2027-12-31）时显示提示条：
   「交易日历需升级，当前按工作日判断」
2. 提示条为信息色（浅蓝），可关闭，关闭后本次会话不再显示
3. 提示不影响计划展示与操作

**验证**：正常年份无提示；若系统时间调到 2028 年后，显示提示条。

---
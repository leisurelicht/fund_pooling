# 实施文档 7. 设置页

> **本份学什么**：Django 的 CSV 响应 (`HttpResponse` + `csv.writer`)、
> 用户级设置的 `OneToOneField` 读写模式、
> Vue 的 `localStorage` 读写做客户端偏好存储、
> 卡片两列布局 (`grid-template-columns: 1fr 1fr`) 与窄屏折一列。
>
> 前置知识：02.5 的渠道与同步接口已可用。

> 前置依赖：已完成 02-models、02.5-shared-infra（渠道 API、同步端点、结算命令）。

> 状态：待实施 | 对应设计：§八（设置）、架构 §3.5/3.11/3.4/5.4
>
> 设置页包含渠道管理、数据源、手工汇率、数据导出/清空/重算、外观五块。除外观存 localStorage 外，其余全部走后端接口。

---

## 步 1：渠道列表与新建接口

**后端**：
1. `views.py` 加 `ChannelListView`（GET 列表 / POST 新建）
2. GET 返回分页列表，每行：`id`、`name`、`type`、`is_default`、`is_archived`；按 `-is_default, name` 排序；支持 `include_archived`（默认 true）
3. POST 接受 `name`、`type`（`third_party` / `bank` / `broker` / `direct`）；首个渠道自动设为默认
4. 不约束 `(user, name)` 唯一：归档后允许同名重建
5. 路由：`/api/channels/`

**前端**：
1. `api/portfolio.ts` 加 `fetchChannels(params): Promise<Paginated<Channel>>` 和 `createChannel(data): Promise<Channel>`
2. `types/portfolio.ts` 补 `Channel` interface：`id`、`name`、`type`、`is_default`、`is_archived`
3. 创建 `components/settings/ChannelManager.vue`：标准 `<table>`，列：名称、类型（中文映射）、默认标记、状态、操作
4. 「+ 新建渠道」按钮打开浮层：输入名称、选类型（下拉），提交调 `createChannel`
5. 默认渠道行标注「默认」标签；归档渠道行淡化

**验证**：新建「支付宝」后列表出现该行；再新建「天天基金」，列表两条，支付宝仍为默认。

---

## 步 2：渠道改名、设默认、归档接口

**后端**：端点已由 02.5-shared-infra 步 2 定义。

**前端**：
1. `api/portfolio.ts` 加 `updateChannel(id, data): Promise<Channel>`
2. 每行操作列：非默认渠道显示「设为默认」；已归档显示「取消归档」，未归档显示「归档」
3. 设为默认后旧默认标签消失，新行出现默认标签
4. 归档后该行淡化，类型下拉不再出现该渠道（录入表单共用渠道列表时过滤 `is_archived`）

**验证**：将「天天基金」设为默认，支付宝默认标签消失；将支付宝归档，列表仍可见但淡化。

---

## 步 3：渠道删除接口（引用检查）

**后端**：端点已由 02.5-shared-infra 步 2 定义。

**前端**：
1. `api/portfolio.ts` 加 `deleteChannel(id): Promise<void>`
2. 无引用的渠道操作列显示「删除」（危险色文字）；有引用的渠道不显示删除按钮，改为灰色「已使用」提示
3. 点击删除弹出确认框：「确定删除渠道『XXX』？已归档的渠道可直接归档而非删除。」确认后调 `deleteChannel`
4. 409 时展示后端返回的 `detail`
5. 删除成功后列表刷新；若删除的是默认渠道，新默认标签自动出现在顺延渠道上

**验证**：新建一个空渠道后删除，成功；对有交易的渠道点删除返回 409，前端展示提示。

---

## 步 4：UserSettings 读写接口与数据源卡片

**后端**：
1. `views.py` 加 `SettingsView`（GET / PATCH）
2. GET 返回：`price_sync_enabled`、`fx_sync_enabled`、`price_synced_at`（ISO 8601 或 null）、`fx_synced_at`、`last_sync_failures`（失败清单数组，可空）
3. PATCH 接受 `price_sync_enabled` / `fx_sync_enabled`，至少一个；更新对应字段
4. 用户首次访问时自动创建 UserSettings 行（默认两开关均为 true，同步时间为 null）
5. 路由：`/api/settings/`

**前端**：
1. `api/portfolio.ts` 加 `fetchSettings(): Promise<UserSettings>` 和 `updateSettings(data): Promise<UserSettings>`
2. `types/portfolio.ts` 补 `UserSettings` interface：`price_sync_enabled`、`fx_sync_enabled`、`price_synced_at`、`fx_synced_at`、`last_sync_failures`
3. 创建 `components/settings/DataSourceCard.vue`：一张卡片，两行开关 + 状态
4. 价格同步行：开关 + 「更新至 YYYY-MM-DD HH:MM」或「从未同步」；失败时显示「同步失败（日期）」
5. 汇率同步行：同价格行；从未同步过汇率时显示「外币资产无法折算」
6. 「立即同步」按钮：调 `POST /api/assets/sync/`，返回后刷新 settings 并展示结果（成功 N 只 / 失败 M 只）
7. 失败清单：`last_sync_failures` 非空时展开显示，每项列出资产代码、日期、原因

**验证**：关闭价格同步开关，PATCH 后 GET 确认 `price_sync_enabled: false`；点立即同步，按钮 loading 后展示结果。

---

## 步 5：手工汇率接口与弹窗

**后端**：
1. `views.py` 加 `FxRateView`（POST 新建 / DELETE 删除）
2. POST 接受 `date`、`base`、`quote`、`rate`；若该 `(base, quote, date)` 已有记录（无论 source），覆盖写入并标记 `source=manual`
3. 约束：`(base, quote, date)` 唯一，允许手动覆盖自动拉取的行——覆盖后 source 变为 manual，同步任务不再改写
4. DELETE 接受 query 参数 `date`、`base`、`quote`；只允许删除 `source=manual` 的行；删除后同步任务会把它当缺失重新拉取
5. 路由：`/api/fx-rates/`

**前端**：
1. `api/portfolio.ts` 加 `createFxRate(data): Promise<void>` 和 `deleteFxRate(params): Promise<void>`
2. 在 `DataSourceCard.vue` 中加「手工填汇率」按钮
3. 点击打开浮层：选币种对（默认 USD/CNY）、选日期、填汇率（正数，最多 6 位小数）
4. 提交调 `createFxRate`，成功后关闭浮层并刷新 settings
5. 汇率列表中手工行显示「手工」标签并提供删除按钮；后端同步的历史行不可删（source=auto）

**验证**：填 2026-11-20 USD/CNY 汇率 7.2500，POST 成功；再次 GET settings，fx_synced_at 不因此自动更新（手工不等于同步成功）。

---

## 步 6：快照区间重算接口与入口

**后端**：
1. `views.py` 加 `SnapshotRecalculateView`（POST）
2. 接受 `from_date`、`to_date`（YYYY-MM-DD），`from_date` ≤ `to_date`
3. 遍历区间内每一天：当日数据完整（无 missing_price 且无 missing_fx）的快照跳过不改写；数据不完整的日期重新结算
4. 返回结果：`{ recalculated: ["2026-11-20", ...], skipped: [{"date": "2026-11-21", "reason": "数据完整"}, ...], total: N }`
5. 空区间返回 400；区间超过 365 天返回 400（防止一次重算太久）
6. 路由：`/api/snapshots/recalculate/`

**前端**：
1. `api/portfolio.ts` 加 `recalculateSnapshots(data): Promise<RecalculateResult>`
2. 创建 `components/settings/RecalculateDialog.vue`：浮层，选起止日期（两个 date input），默认 `to` 为今天、`from` 为 30 天前
3. 点击「开始重算」前二次确认：「将重算 2026-11-01 至 2026-11-26 的快照。数据完整的日期将被跳过。」
4. 提交后展示结果：重算了 N 天、跳过了 M 天（列出日期与原因）；总天数
5. 数据卡片中的「重算快照」按钮触发该浮层

**验证**：选 7 天区间重算，返回 3 个 recalculated + 4 个 skipped；选 400 天区间返回 400。

---

## 步 7：数据导出与清空接口

**后端**：
1. `views.py` 加 `ExportTransactionsView`（GET）：返回当前用户全部交易流水的 CSV 文件
2. CSV 列：`trade_date`、`asset_code`、`asset_name`、`type`、`venue`、`channel_name`、`amount`、`currency`、`fx_rate`、`shares`、`nav`、`fee`、`status`、`notes`、`created_at`
3. 金额/份额/价格/汇率等数值列保持原始精度；`Content-Type: text/csv`，`Content-Disposition: attachment`
4. 路由：`/api/export/transactions/`
5. `views.py` 加 `DataClearView`（POST）：接受 `confirm_text`，必须与当前用户的确认口令一致
6. 确认口令为当前用户的 `id` 的字符串形式（写入 uint id 确认）；不匹配返回 400
7. 清空范围：删除当前用户的所有 Transaction、SIPPlan、Channel、DailySnapshot、UserSettings；保留共享的 Asset、AssetPrice、FxRate
8. 所有删除在同一事务内完成；先返回各表删除计数，再提交事务
9. 路由：`/api/data/clear/`

**前端**：
1. `api/portfolio.ts` 加 `exportTransactions(): Promise<Blob>`（触发浏览器下载）和 `clearData(data): Promise<ClearResult>`
2. 创建 `components/settings/DataActions.vue`：卡片内「导出数据」「重算快照」「清空所有数据」三个按钮
3. 「导出数据」点击直接调 `exportTransactions`，触发 CSV 下载，文件名 `transactions_YYYY-MM-DD.csv`
4. 「清空所有数据」点击打开确认框：
   - 先调一次数据统计（可复用已有接口或新增 `GET /api/data/stats/` 返回各表计数）展示范围
   - 若无可复用的统计接口，则在确认框中说明「将删除所有交易、定投计划、渠道与快照，保留资产字典」
   - 输入框 placeholder「输入用户 ID 以确认」；未输入时「清空」按钮 disabled
   - 输入匹配后调 `clearData`，成功后跳转总览（此时总览为空状态）
5. 「清空所有数据」按钮用危险色

**验证**：点导出下载 CSV，用 Excel 打开列完整；输入错误 confirm_text 返回 400；输入正确后数据清空、总览显示空状态。

---

## 步 8：外观设置

**后端**：无，纯前端。

**前端**：
1. `localStorage` 键 `preferes-ui`，存储 JSON：`{ theme: "system" | "light" | "dark", greenUp: boolean }`
2. 默认值：`{ theme: "system", greenUp: false }`（默认红涨绿跌）
3. 创建 `components/settings/AppearanceCard.vue`：一张卡片，两行设置
4. 主题行：三选一（跟随系统 / 浅色 / 深色），用分段按钮或 radio group
5. 绿涨红跌行：开关，默认关闭（红涨绿跌）
6. 修改后即时写入 localStorage，同时更新 `<html>` 的 `data-theme` 属性与 CSS 变量
7. 主题为 `system` 时监听 `prefers-color-scheme` 变化
8. 绿涨红跌切换时交换 `--rise` 与 `--fall` CSS 变量值
9. `composables/useAppearance.ts` 封装读写逻辑，页面挂载时从 localStorage 读取并应用

**验证**：切换为深色，页面立即变暗，刷新后仍为深色；切换绿涨红跌，总览页涨跌色互换。

---

---

## 步 9：提醒占位卡片

**后端**：无。

**前端**：
1. `SettingsView.vue` 底部追加一张与其余卡片样式一致的占位卡片
2. 文案：「定投扣款提醒将在后续版本上线，暂不提供入口」
3. 不可点击，不做交互

**验证**：设置页底部显示该占位文字。
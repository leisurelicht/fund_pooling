# 实施文档 7. 设置页

> **本份学什么**：Django 的 CSV 响应 (`HttpResponse` + `csv.writer`)、
> 用户级设置的 `OneToOneField` 读写模式、
> Vue 的 `localStorage` 读写做客户端偏好存储、
> 卡片两列布局 (`grid-template-columns: 1fr 1fr`) 与窄屏折一列。
>
> 渠道管理复用 02.5 步 2。步 6 的区间重算入口可以提前供 04 步 3 使用，直接用已存流水、价格和汇率调用按日结算。只有步 4 的真实同步验收依赖 02.5 步 4 的行情适配器。

> 状态：步 1、2、6 已验收，已完成 3/9 步 | 对应设计：§八（设置）、架构 §3.5/3.11/3.4/5.4
>
> 设置页包含渠道管理、数据源、手工汇率、数据导出/清空/重算、外观五块。除外观存 localStorage 外，其余全部走后端接口。

---

## 步 1：渠道列表与新建接口

**后端**：
1. `views/channels.py` 加 `ChannelListCreateView`（GET 列表 / POST 新建）
2. GET 返回分页列表，每行：`id`、`name`、`type`、`is_default`、`is_archived`；按 `-is_default, name` 排序；支持 `include_archived`（默认 true）
3. POST 接受 `name`、`type`（`third_party` / `bank` / `broker` / `direct`）；首个渠道自动设为默认
4. 不约束 `(user, name)` 唯一：归档后允许同名重建
5. 路由：`/api/portfolio/channels/`

**前端**：
1. `api/portfolio/channels.ts` 加 `fetchChannels(params): Promise<Paginated<Channel>>` 和 `createChannel(data): Promise<Channel>`
2. `types/portfolio/channels.ts` 补 `Channel` interface：`id`、`name`、`type`、`is_default`、`is_archived`
3. 创建 `components/settings/ChannelManager.vue`：标准 `<table>`，列：名称、类型（中文映射）、默认标记、状态、操作
4. 「+ 新建渠道」按钮打开浮层：输入名称、选类型（下拉），提交调 `createChannel`
5. 默认渠道行标注「默认」标签；归档渠道行淡化

**验证**：新建「支付宝」后列表出现该行；再新建「天天基金」，列表两条，支付宝仍为默认。

### 步 1 验收记录

2026-12-15，Chrome 159 访问生产构建，在本机隔离 PostgreSQL 17.12 测试库完成联验。独立审查通过。

| 场景 | 实测结果 |
|---|---|
| 新建与默认 | 空账本新建「支付宝」后标为默认，再建「天天基金」后共两条，「支付宝」仍排首位且为唯一默认。四种渠道类型均可保存并显示中文名。另一账本的渠道不在列表中。 |
| 归档与分页 | 归档渠道淡化，允许同名重建。默认及显式 `1`、`true` 均包含归档，`0`、`false` 只列使用中的渠道。接口默认每页 20 条，上限 100 条，默认标记和名称都相同时按主键排序。设置页每页 10 条，新建后可按 ID 定位到第 4 页的第 31 条。 |
| 表单与重试 | 64 个表情字符可保存，65 个阻止提交。延迟响应期间重复点击只提交一次。模拟 400 可见字段提示，未收到成功回执时提示先核对。新建成功后模拟列表返回 503，重试只发 GET。 |
| 布局与重算 | 320 至 1280 像素共 10 档宽度下，设置卡片和浮层均未横向溢出。独立重算和带日期预填的重算入口均可用。全局顶栏在 641、700 像素下仍有既有溢出，见 08 步 1。 |

389 项后端测试、80 项前端测试、静态检查与生产构建通过。OpenAPI 校验零错误，保留 8 条既有枚举命名提示。

---

## 步 2：渠道改名、设默认、归档接口

**后端**：端点已由 02.5-shared-infra 步 2 定义。

**前端**：
1. `api/portfolio/channels.ts` 加 `updateChannel(id, data): Promise<Channel>`
2. 每行操作列：非默认渠道显示「设为默认」；已归档显示「取消归档」，未归档显示「归档」
3. 设为默认后旧默认标签消失，新行出现默认标签
4. 归档后该行淡化，类型下拉不再出现该渠道（录入表单共用渠道列表时过滤 `is_archived`）

**验证**：将「天天基金」设为默认，支付宝默认标签消失；将支付宝归档，列表仍可见但淡化。

### 步 2 验收记录

2026-12-15，Chrome 159 访问生产构建，使用本机隔离 PostgreSQL 17.12 测试库联验。独立审查通过。

普通录入隐藏已归档渠道。[04 步 1](04-transactions.md#步-1-验收记录) 与 [05 步 1](05-sips.md#步-1-验收记录) 需要保留原计划的实扣记录，因此场外买入单独提供「补记已归档渠道的定投实扣」。勾选后只列出已归档渠道，必须选择与资产、渠道匹配的原计划。

| 场景 | 实测结果 |
|---|---|
| 设置页 | 「天天基金」设为默认后「支付宝」不再标记默认。归档后该行仍可见并淡化，可取消归档。归档默认渠道时默认顺延，全部归档后恢复一条，该条自动成为默认。改名和设默认可跨页找回原行。 |
| 引用与隔离 | 渠道改名后 ID 不变，归档后原交易仍显示该渠道名称。向另一账本的渠道提交改名、设默认、归档均返回 404。 |
| 普通录入与历史补记 | 27 条使用中渠道和 2 条归档渠道分布于多页。普通买入、卖出及建仓均隐藏归档渠道。补记时未选原计划不能提交，取消勾选或切到场内会清空旧渠道和计划。实际按已结束计划 #1 补记 300 元，数据库保存为定投来源、待确认。 |
| 交互与重试 | 320 至 1280 像素共 11 档宽度下设置卡片无横向溢出，另验 64 字符渠道下拉。模拟 400 可修改重试，延迟 PATCH 期间其他行操作不可用，PATCH 成功后 GET 返回 503 时重试仅重读列表。 |

391 项后端测试、57 项渠道与记账定投专项复测、85 项前端测试、静态检查和生产构建通过。

---

## 步 3：渠道删除接口（引用检查）

**后端**：端点已由 02.5-shared-infra 步 2 定义。

**前端**：
1. `api/portfolio/channels.ts` 加 `deleteChannel(id): Promise<void>`
2. 无引用的渠道操作列显示「删除」（危险色文字）；有引用的渠道不显示删除按钮，改为灰色「已使用」提示
3. 点击删除弹出确认框：「确定删除渠道『XXX』？已归档的渠道可直接归档而非删除。」确认后调 `deleteChannel`
4. 409 时展示后端返回的 `detail`
5. 删除成功后列表刷新；若删除的是默认渠道，新默认标签自动出现在顺延渠道上

**验证**：新建一个空渠道后删除，成功；对有交易的渠道点删除返回 409，前端展示提示。

---

## 步 4：UserSettings 读写接口与数据源卡片

**后端**：
1. `views/` 下加 `SettingsView`（GET / PATCH）
2. GET 返回：`price_sync_enabled`、`fx_sync_enabled`、`price_synced_at`（ISO 8601 或 null）、`fx_synced_at`、`last_sync_failures`（失败清单数组，可空）
3. PATCH 接受 `price_sync_enabled` / `fx_sync_enabled`，至少一个；更新对应字段
4. 用户首次访问时自动创建 UserSettings 行（默认两开关均为 true，同步时间为 null）
5. 路由：`/api/portfolio/settings/`

**前端**：
1. `api/portfolio.ts` 加 `fetchSettings(): Promise<UserSettings>` 和 `updateSettings(data): Promise<UserSettings>`
2. `types/portfolio.ts` 补 `UserSettings` interface：`price_sync_enabled`、`fx_sync_enabled`、`price_synced_at`、`fx_synced_at`、`last_sync_failures`
3. 创建 `components/settings/DataSourceCard.vue`：一张卡片，两行开关 + 状态
4. 价格同步行：开关 + 「更新至 YYYY-MM-DD HH:MM」或「从未同步」；失败时显示「同步失败（日期）」
5. 汇率同步行：同价格行；从未同步过汇率时显示「外币资产无法折算」
6. 「立即同步」按钮：调 `POST /api/portfolio/assets/sync/`，返回后刷新 settings 并展示结果（成功 N 只 / 失败 M 只）
7. 失败清单：`last_sync_failures` 非空时展开显示，每项列出资产代码、日期、原因

**验证**：关闭价格同步开关，PATCH 后 GET 确认 `price_sync_enabled: false`；点立即同步，按钮 loading 后展示结果。

---

## 步 5：手工汇率接口与弹窗

**后端**：
1. 汇率端点支持 GET 列表、POST 填写、DELETE 删除。列表按日期倒序分页，允许按币种对筛选，返回日期、币种对、汇率和来源，供手工汇率管理使用。
2. POST 接受 `date`、`base`、`quote`、`rate`；若该 `(base, quote, date)` 已有记录（无论 source），覆盖写入并标记 `source=manual`
3. 约束：`(base, quote, date)` 唯一，允许手动覆盖自动拉取的行——覆盖后 source 变为 manual，同步任务不再改写
4. DELETE 接受 query 参数 `date`、`base`、`quote`；只允许删除 `source=manual` 的行；删除后同步任务会把它当缺失重新拉取
5. 路由：`/api/portfolio/fx-rates/`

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
1. `views/snapshots.py` 加 `SnapshotRecalculateView`（POST）
2. 接受 `from_date`、`to_date`（YYYY-MM-DD），`from_date` ≤ `to_date`
3. 仅对当前用户，从起日至止日逐日重算（含首尾）；已有快照覆盖，缺失快照补建。价格和汇率齐全的日期同样重算，缺数日期按日常结算规则记录原因。逐日使用前序快照计算收益，写入范围以用户确认的区间为准。
4. 返回实际重算的日期与总天数。例如连续两天都成功时返回 `{ recalculated: ["2026-11-20", "2026-11-21"], skipped: [], total: 2 }`。
5. 空区间、超过 365 天或结束日期晚于上海当日均返回 400。上海时间 23:50 前的当日结果标记为 `pending_close`，日终按最新流水更新同一张快照。总览和后续收益计算只采用已结算的快照作基准。
6. 路由：`/api/portfolio/snapshots/recalculate/`

**前端**：
1. `api/portfolio/snapshots.ts` 加 `recalculateSnapshots(data): Promise<RecalculateResult>`
2. 创建 `components/settings/RecalculateDialog.vue`：从补录提示进入时预填受影响区间，允许调整。从设置页独立进入时，默认选过去 30 天至今天。
3. 点击「开始重算」前二次确认：「将根据最新流水重新计算所选日期的持仓和收益，覆盖区间内已有的快照。」
4. 提交后展示结果：重算了 N 天、跳过了 M 天（列出日期与原因）；总天数
5. 数据卡片中的「重算快照」按钮触发该浮层

**验证**：周三、周四已有快照，价格和汇率均齐全。一笔原先待确认的买入于周五补录周三为实际确认日，页面提示自周三起受影响。关闭提示后原快照保留；选择周三至周四并确认，两天均列入 `recalculated`，周三由在途转为持仓，周四按修正后的周三基准计算收益。重复重算结果一致，区间外快照保留。选 400 天区间仍返回 400。

### 步 6 验收记录

2026-12-12，在隔离 PostgreSQL 17.12 上用 Chrome 访问生产构建，通过实际 HTTP 请求核对设置页与数据库结果。第二轮独立复审通过。

登录用户向 `POST /api/portfolio/snapshots/recalculate/` 提交 `from_date` 和 `to_date`。接口返回写入日期 `recalculated`、含日期和原因的 `skipped` 及含首尾的总天数 `total`。设置页默认从上海日期的 30 天前选至今天。04 步 1 在新建历史交易后给出建议区间，04 步 3 将接入实际确认和失败结果。链接目标为 `/settings?from_date=YYYY-MM-DD&to_date=YYYY-MM-DD`。用户可以调整日期，二次确认后才发送重算请求。

04 步 1 联调中，按成交汇率 6.5 补记 300 USD 后，从回执进入设置页并确认重算，该日在途更新为 1,950 CNY。对相距超过 365 天的两张受影响快照，回执按时间顺序分别给出可执行区间。打开各自窗口再取消，原快照及记录数均保持不变。[创建交易验收记录](04-transactions.md#步-1-验收记录)

每次区间重算额外占用一个短期 PostgreSQL 连接，先按顺序取得行情共享锁和当前用户行锁。主连接随后开启可重复读事务，区间内每一天都能看到同一版本的流水、回单、价格和汇率。每个日期使用一个保存点，事务提交后释放锁和额外连接。

| 场景 | 实测结果 |
|---|---|
| 补录与二次确认 | 在隔离库将 500 元待确认申购补录为周三确认 50 份。打开预填周三至周五的窗口后取消，两张旧快照仍各有 500 元在途。调整为周三至周四并确认，市值依次为 550、600 元，在途均归零，两日收益各为 50 元。周四以前一天的 550 元为基准，收益率为 9.0909%。 |
| 范围与权限 | 重复请求得到相同快照。补建缺失日期时也保留区间外及另一账本的快照。含闰日的 365 天成功写入 365 张，空区间、倒序、非法日期、366 天和 400 天均返回 400，匿名请求返回 403。 |
| 缺数与失败 | 缺行情的日期仍列入 `recalculated`，当日收益为空并记录缺数原因。补齐价格和汇率后可自动修复。单日数值超出存储精度时回滚该日，保留已成功的前序日期，逐日列出该日及后续日期的跳过原因。修正数据后可重试。 |
| 并发修改 | 周三与周四之间，另一连接提交实际确认。首轮两日各有 500 元在途，下一轮两日均按已确认交易结算。另测同时修改份额与次日净值，首轮市值为 550、600 元，下一轮为 660、780 元。等待行情或账本写锁后可见刚提交的数据，三个同账本并发请求均完成。 |

204 项后端测试、11 项前端测试、静态检查和生产构建通过。OpenAPI 校验零错误，另有两条既有枚举命名提示。

---

## 步 7：数据导出与清空接口

**后端**：
1. `views/` 下加 `ExportTransactionsView`（GET）：返回当前用户全部交易流水的 CSV 文件
2. CSV 列：`trade_date`、`asset_code`、`asset_name`、`type`、`venue`、`channel_name`、`amount`、`currency`、`fx_rate`、`shares`、`nav`、`fee`、`status`、`notes`、`created_at`
   - 末尾追加 `confirmed_amount`、`refund_amount`、`failed_on`。已确认场外买入按流水口径导出。申购全额失败时导出确认金额 0、全额应退及失败日期。待确认或不适用的结果字段留空，买入的原金额列继续表示实扣金额。
   - 整笔赎回失败导出原申请份额、`status=failed` 和平台失败日，成交毛额和手续费为 0。申购确认金额及应退款列留空。
   - 追加 `net_proceeds` 列。场外赎回导出流水中已确认的净款，分次成交填已确认净款的原币合计。整笔失败填 0，尚无成交的待确认申请及其他交易类型留空。保留原有毛额和费用列。
   - 赎回成交回单未提供费用时，CSV 的 `fee` 单元格留空，回单明确免收时导出 `0.00`。分次赎回合并导出时，仅在各次已成交回单的费用都已知时填写费用合计。净款照常导出。
3. 金额/份额/价格/汇率等数值列保持原始精度；`Content-Type: text/csv`，`Content-Disposition: attachment`
4. 路由：`/api/portfolio/export/transactions/`
5. `views/` 下加 `DataClearView`（POST）：接受 `confirm_text`，按当前登录用户限定清空范围
6. 按功能设计校验固定文字「确认删除」，不匹配时返回 400
7. 仅删除当前用户的 Transaction、SIPPlan、Channel、DailySnapshot、UserSettings。共享的 Asset、AssetPrice、FxRate 全部保留，包含当前用户手工录入的基金价格和汇率。
8. 沿用交易写入的用户行锁，在同一事务清理交易及其回单、结案与操作记录，再清理其引用的个人计划和渠道。事务提交成功后返回各表删除计数；失败整笔回滚。
9. 路由：`/api/portfolio/data/clear/`

**前端**：
1. `api/portfolio.ts` 加 `exportTransactions(): Promise<Blob>`（触发浏览器下载）和 `clearData(data): Promise<ClearResult>`
2. 创建 `components/settings/DataActions.vue`：卡片内「导出数据」「重算快照」「清空所有数据」三个按钮
3. 「导出数据」点击直接调 `exportTransactions`，触发 CSV 下载，文件名 `transactions_YYYY-MM-DD.csv`
4. 「清空所有数据」点击打开确认框：
   - 先调 `GET /api/portfolio/data/stats/` 展示当前用户各类个人数据计数。预览与清空共用范围，实际删除数以提交成功的响应为准
   - 确认框列出本账本将删除的交易、定投计划、渠道、快照和设置，并注明「保留资产字典及全部价格、汇率（含手工录入）」。有统计结果时同时显示对应条数。
   - 输入框提示「请输入『确认删除』」，输入完全匹配时启用「清空」按钮
   - 输入匹配后调 `clearData`，成功后跳转总览（此时总览为空状态）
5. 「清空所有数据」按钮用危险色

**验证**：点导出下载 CSV，用 Excel 打开列完整；输入错误 confirm_text 返回 400；输入正确后数据清空、总览显示空状态。

**共享数据保留验收**　在测试账本准备手工录入及自动同步的基金价格和汇率，让另一测试账本使用其中的手工值估值。清空第一个测试账本后，按资产或币种对、日期核对原记录的数值和来源，四类记录均可查，另一账本按原值估值。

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

# 实施文档 6. 资产详情页

> **本份学什么**：DRF 嵌套 Serializer（资产 + 价格 + 持仓 + 交易一次性返回）、
> Vue 路由参数 (`useRoute().params.code`) 驱动数据请求、
> SVG 折线图的简易手写（不引入图表库）、
> 手工数据的 upsert 模式（同日 auto → manual 升级）、
> `sessionStorage` 的读写实现跨页状态恢复。
>
> 前置知识：03-overview 的持仓接口已可用，04-transactions 的交易列表可筛选。

> 状态：待实施 | 对应设计：§七（资产详情页）、架构 §3.2/3.3/5.4/5.5
>
> 每一组「后端→前端」是一个可独立验证的交付单。资产详情合并为一个接口一次返回，避免前端处理「资产已拿到、价格还在路上」的中间态。

---

## 步 1：资产详情接口

**后端**：
1. `views.py` 加 `AssetDetailView`（`GET /api/portfolio/assets/{code}/`），一次返回四段：
   - **资产本体**：`code`、`name`、`type`、`currency`、`market`、`is_listed`、`manager`、`risk_level`、`status`
   - **价格分组**：`prices: { nav: [{date, price, source}], close: [...], iopv: [...] }`，每个 kind 取最近 30 天，倒序
   - **我的持仓**：当前用户在该资产下所有 `(channel, venue)` 分组的持仓行，字段含 `channel_id`、`channel_name`、`venue`、`shares`、`cost_per_share`、`remaining_cost`、`remaining_cost_original`、`cost_fx_rate`、`market_value`、`market_value_original`、`holding_gain`、`holding_gain_pct`、`cumulative_gain_pct`、`realized_gain`、`holding_days`，以及该资产的年化收益率 `annualized_return`（IRR 样本不足时 null）；无持仓时 `holdings` 为 null
   - **最近交易**：`recent_transactions`，默认 10 条，按 `trade_date` 倒序，字段含 `id`、`type`、`venue`、`channel_name`、`amount`、`shares`、`nav`、`status`、`trade_date`
2. 持仓行市值与总览共用 02.5 步 5 的估值取价。场外用单位净值，场内用不复权收盘价。沿用旧价时标价格日期，达到缺价条件时市值为 null。历史价格列表继续展示实际已公布的记录。
3. 顶层 `annualized_return` 使用当前用户在该资产的投资者现金流，期末终值取该资产跨渠道和场所的持仓市值加在途申购款。在途、部分确认、全额退款三种状态均与组合接口共用同一口径，其他资产的流水和估值缺口只影响它们所属的计算范围。
4. 资产字典与价格全局共享，代码不存在时返回 404。持仓、交易和年化收益按登录用户过滤。

**前端**：
1. `api/portfolio.ts` 加 `fetchAssetDetail(code: string): Promise<AssetDetail>`
2. `types/portfolio.ts` 补充 `AssetDetail` 接口（四段类型）
3. `views/AssetDetailView.vue` 改为完整页面壳：左上返回按钮 + 资产名称标题，下方四个区块占位（头部数据、我的持仓、价格走势、最近交易），数据由 `useAssetDetail` 提供
4. `composables/useAssetDetail.ts` 封装：接收 `code`，调用 `fetchAssetDetail`，返回 `asset`、`prices`、`holdings`、`recentTransactions` 及 loading/error 状态

**验证**：用 curl 调用 `/api/portfolio/assets/000001/`，返回四段齐全；持仓行按渠道+场所分组；无持仓资产 `holdings` 为 null；不存在的 code 返回 404。

---

## 步 2：头部数据区（净值 / 收盘价 / 折溢价）

**后端**：已由步 1 提供（`is_listed` 与价格分组中的最新 `nav` / `close`）。

**前端**：
1. 创建 `components/asset-detail/AssetHeader.vue`：
   - 资产名称（24px 600）+ 类型 · 风险等级（次要色）
   - **场外资产**（`is_listed=false`）：只显示「最新净值 X.XXXX」，数据取自 `prices.nav[0].price`
   - **上市资产**（`is_listed=true`）：显示「收盘价 X.XXXX · 净值 X.XXXX · 折溢价 +X.XX%」，折溢价 = close ÷ nav − 1；缺净值时折溢价显示「—」
   - 价格旁标注日期（`prices.nav[0].date` / `prices.close[0].date`）
   - 缺价时价格显示「—」，悬浮提示「暂无价格」
2. 套入 `AssetDetailView.vue` 顶部

**验证**：场外基金页面只显示净值一行；ETF 页面显示收盘价+净值+折溢价三行；缺净值时折溢价为「—」；缺收盘价时收盘价显示「—」。

---

## 步 3：持仓摘要区（三种收益率）

**后端**：已由步 1 提供（`holdings` 数组及 `annualized_return`）。

**前端**：
1. 创建 `components/asset-detail/HoldingsSummary.vue`：
   - 表格：列 = 渠道/场所 | 持有份额 | 成本价 | 市值 | 收益 | 持仓收益率 | 累计收益率
   - 每行对应一条 `holdings` 元素：渠道用 `channel_name`，场所用胶囊标签（场内/场外）
   - 数字右对齐、`tabular-nums`；涨跌用颜色 + 正负号 + 箭头三重编码
   - **合计行**（sticky bottom）：份额合计、持仓成本（CNY 总额）、市值合计、收益合计；注意「成本价」是原币摊薄单价，合计行的「持仓成本」是 CNY 总额——标签分开写
   - **三种收益率**在合计行上方或独立区域展示，并标注口径：
     - 持仓收益率：`holding_gain_pct`（每条持仓行各自）
     - 自建账起累计收益率：`cumulative_gain_pct`（分子与累计投入成本分别跨渠道合计后相除，见架构 §4.2）。累计收益金额含建账前已实现收益。
     - 年化收益率：`annualized_return`（IRR，该资产合并），样本不足时显示「—」并悬浮提示「现金流样本不足」
   - 无持仓时 `holdings` 为 null，显示空状态「暂无该资产的持仓记录」
2. 套入 `AssetDetailView.vue`

**验证**：多渠道持仓分行显示，场所胶囊可区分；三种收益率数字正确、口径标注可见；年化样本不足时显示「—」；合计行成本标签为「持仓成本」而非「成本价」。

复用 03-overview 步 1 的历史收益用例，从总览进入该基金详情后，核对「累计收益」为 250 元、「自建账起累计收益率」为 5%。

---

## 步 4：价格区间接口与走势图

**后端**：
1. `views.py` 加 `AssetPriceRangeView`（`GET /api/portfolio/assets/{code}/prices/`）
2. 参数：`kind`（nav / close，不传默认 nav）、`from`、`to`（`YYYY-MM-DD`，必填）
3. 返回按日期升序的数组：`[{date, price, source}]`，不分页（时间序列翻页拼不起来）
4. `from` 早于最早数据时从最早数据开始返回；`to` 晚于最晚数据时以最晚数据结束

**前端**：
1. `api/portfolio.ts` 加 `fetchAssetPrices(code: string, params: {kind, from, to}): Promise<PricePoint[]>`
2. 创建 `components/asset-detail/PriceChart.vue`：
   - 工具栏：时间范围切换 `[近1月] [近3月] [近1年] [全部]`
   - **场外资产**：只画净值一条线，不显示 kind 切换
   - **上市资产**：`[净值] [收盘价]` 切换，默认净值；右侧标注当前折溢价
   - 折线图用 Canvas 或轻量图表库，不用 ECharts 等重依赖；Y 轴自适应，X 轴标注关键日期
   - 无数据时显示空状态「暂无价格数据」
3. `composables/useAssetPrices.ts` 封装：接收 `code` 和 `kind`/`range`，请求区间数据
4. 套入 `AssetDetailView.vue`

**验证**：切换时间范围，图表重新拉取并重绘；`kind=close` 与 `kind=nav` 数据不同；场外资产不显示 kind 切换。

---

## 步 5：手工填价格与价格列表

**后端**：
1. `views.py` 加 `AssetPriceWriteView`（`POST /api/portfolio/assets/{code}/prices/`）
   - 请求体：`date`（`YYYY-MM-DD`）、`kind`（nav / close / iopv）、`price`（正 Decimal）
   - 逻辑：同一 `(asset, date, kind)` 已有 `source=auto` 的行时，将该行 `source` 改为 `manual` 并更新 `price`；无行时新建 `source=manual`
   - 保存后调用 02.5 步 5 的回补流程，按资产、价格类型和所属日找到使用该价格的暂估及缺数快照，同时更新依赖其估值的下一张快照的收益。两项缺口计数为零的暂估日也在范围内。
   - 返回更新后的价格行：`{date, kind, price, source}`
2. `views.py` 加 `AssetPriceDeleteView`（`DELETE /api/portfolio/assets/{code}/prices/`）
   - 参数：`date`、`kind`（Query 参数，必填）
   - 仅 `source=manual` 的行可删除；auto 行返回 409 `{"detail": "自动同步的价格不可删除"}`
   - 删除后同步任务会把它当缺失重新拉取
   - 删除后重新判断受影响暂估与缺数日期的取价，按同一回补流程更新依赖；已完整且无依赖的历史修正由用户选择区间重算。
   - 返回 204

**前端**：
1. `api/portfolio.ts` 加 `createAssetPrice(code, body)` 和 `deleteAssetPrice(code, params)`
2. 创建 `components/asset-detail/PriceList.vue`：
   - 上方「填写价格」按钮，点击弹出浮层：日期选择器 + kind 下拉（场外默认 nav 且不可切换；上市资产可选 nav/close/iopv）+ 价格输入框 → 提交
   - **价格列表**：取 `prices` 中所有 kind 合并，按日期倒序，每行：日期 | kind 标签 | 价格 | 来源标记（`auto` → 灰色「自动」胶囊，`manual` → 蓝色「手工」胶囊）
   - 手工行右侧有删除按钮（× 或垃圾桶图标），点击二次确认后调用 DELETE；成功后从列表移除并提示「已删除，同步时将重新拉取」
   - 自动行不显示删除按钮
   - 空列表显示「暂无价格记录」
3. `composables/useAssetPrices.ts` 扩展：`createPrice`、`deletePrice` 方法，操作后刷新价格列表
4. 套入 `AssetDetailView.vue` 价格区块下方

**验证**：手工填一个价格，列表中该行显示蓝色「手工」胶囊；再 POST 同一天同一 kind，price 更新但 source 保持 manual；删除手工行后该行消失；尝试删除 auto 行返回 409。

---

## 步 6：最近交易时间线

**后端**：已由步 1 提供（`recent_transactions`）。

**前端**：
1. 创建 `components/asset-detail/RecentTransactions.vue`：
   - 列表每条：日期 | 类型（买入/卖出/分红等，用胶囊标签）| 渠道 | 金额 | 份额 | 价格 | 状态
   - 最多显示 10 条，底部「查看全部 →」链接跳转 `/transactions?asset={code}`（预填该资产的筛选条件）
   - 无交易时显示「暂无交易记录」
2. 套入 `AssetDetailView.vue`

**验证**：列表按日期倒序；「查看全部」跳转到交易页并已预填资产筛选。

---

## 步 7：返回按钮保留来源状态

**后端**：无，纯前端。

**前端**：
1. 在 `AssetDetailView.vue` 左上返回按钮点击时：
   - 读取 `document.referrer` 或路由 history 判断来源
   - 若来源为总览页（`/`）：从 `sessionStorage` 恢复总览页的筛选（`group`、`ordering`、`include_zero`）和滚动位置（`scrollTop`）；`router.back()` 返回后总览页 `onMounted` 中恢复
   - 若来源为交易页（`/transactions`）：同上恢复交易页的筛选条件（status、asset、channel、type、日期区间）和滚动位置
   - 若无法判断来源或来源非本站：`router.push('/')`
2. **总览页改造**（在总览页 `onBeforeRouteLeave` 中写入；本步负责读取恢复（总览页的写入由本步一并实现，不再跨文档推诿））：离开总览页时（`onBeforeRouteLeave` 或 `watch` 路由）将筛选参数和 `scrollTop` 写入 `sessionStorage`，返回时在 `onMounted` 中恢复
3. **交易页改造**（在交易页 `onBeforeRouteLeave` 中写入；本步一并实现）：同上，将筛选参数写入 URL（已有的不改），滚动位置写 `sessionStorage`

**验证**：从总览页点某行进入详情，筛选已切换为「按渠道」、翻到第 2 页；点返回后回到总览页，仍是「按渠道」视图、第 2 页、滚动位置不变。从交易页进入同理。直接在地址栏输入 `/assets/000001` 再点返回，回到首页。

---

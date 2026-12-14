# 实施文档 6. 资产详情页

> **本份学什么**：DRF 嵌套 Serializer（资产 + 价格 + 持仓 + 交易一次性返回）、
> Vue 路由中的资产代码驱动数据请求、
> SVG 折线图的简易手写（不引入图表库）、
> 手工数据的 upsert 模式（同日 auto → manual 升级）、
> `sessionStorage` 的读写实现跨页状态恢复。
>
> 前置知识：03-overview 的持仓接口已可用，04-transactions 的交易列表可筛选。

> 状态：已完成 4/7，资产详情接口、头部报价、持仓摘要与价格走势均已通过验收 | 对应设计：§七（资产详情页）、架构 §3.2/3.3/5.4/5.5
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

### 步 1 验收记录

2026-12-12，第三轮独立复核通过。使用隔离 PostgreSQL 账本、登录后的 curl 和 Chrome 验证详情接口与总览下钻入口。353 项后端测试、26 项前端测试、静态检查和生产构建通过。OpenAPI 校验零错误，保留 7 条既有枚举命名提示。

| 场景 | 实测结果 |
|---|---|
| 四段与账本归属 | 登录用户读取 `000001`，一次收到顶层资产字段、三组价格、按渠道和场所分开的三行持仓、该资产最近交易。第二个账号能看到相同资产和行情，空账本返回 `holdings: null`、空交易数组和空年化。归档渠道的合法历史持仓可见，误连其他账本渠道的旧交易不会带入持仓、交易或年化。匿名请求返回 403，未知代码返回 404。 |
| 价格与币种 | 三种价格各取上海当天及此前 29 个自然日内的实际记录，按日期倒序。美元场内 10 份按收盘价 14、汇率 7 估值为 980 元，场外同样份额按净值 11 估值为 770 元。成交汇率 6 对应原币成本 100 美元、人民币成本 600 元。缺估值汇率时人民币市值为空。周三 23:49 仍沿用上周五净值并标原日期，23:50 满三个应披露日后场外市值为空，历史净值和有收盘价的场内行仍可读。 |
| 单资产年化 | 期末合并该资产跨渠道、场所的持仓市值及在途申购款。持仓一年价值不变，期末另付 500 元在途，接口返回 `0.0000`。部分确认及全额退款按同一现金流规则退出在途。另一资产缺价时只影响组合年化，现金流样本不足时本资产返回 null。一天内从 1 元升至 8 元的年化整数部分有 332 位，Chrome 显示 `4.24E331%`，普通数值仍保留两位小数。 |
| 最近交易 | 最近 10 笔按交易日倒序，同日再按主键倒序。分批赎回复用交易列表的回单金额和净值口径，2 份按 8 成交、6 份按 10 成交返回金额 76 和空净值。旧版单行确认、作废等状态均可读取。 |
| 代码与既有入口 | 常规代码沿用 `/assets/{code}` 与 `GET /api/portfolio/assets/{code}/`。点段及含保留字符、空白或 Unicode 的代码通过 `/assets?code=…` 与 `GET /api/portfolio/asset-detail/?code=…` 精确读取，如内部换行编码为 `A%0AB`。Chrome 对 11 个样例验证总览点击、刷新、直接打开及既有可用路径，覆盖 `.`、`..`、`A/B`、`A/../B`、换行和中文。生产构建通过 Django SPA 路由及 WhiteNoise 提供资源。代码 `sync` 支持 GET 详情，原有 POST 同步入口继续可用。 |
| 页面壳 | 页面显示资产名称、代码和币种，持仓组数和年化，近 30 天价格记录数，以及最近交易笔数和最新交易日。已验收空态、读取失败后重试、切换账号与返回总览。原客户端函数 `fetchAsset` 与新入口 `fetchAssetDetail` 共用相同取数逻辑。 |

头部净值、收盘价及折溢价由步 2 展开。持仓明细和三种收益率汇总由步 3 展开。价格区间图、手工价格列表、交易时间线分别由步 4–6 展开。离开和返回来源页时保存、恢复筛选与滚动位置由步 7 完成。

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

### 步 2 验收记录

2026-12-12，独立验收通过。使用隔离 PostgreSQL 17 账本和 Django 提供的生产构建，在 Chrome 中核对 9 只资产，覆盖全部 8 种类型、正常、暂停申购和已清盘状态。353 项后端测试、28 项前端测试、静态检查及生产构建通过。

| 场景 | 实测结果 |
|---|---|
| 场外与上市 | 场外混合基金同时有三种行情，头部仅显示最新净值 `1.0050` 及所属日。美元 ETF 的收盘价 `2.3500 USD` 属于 12 月 11 日，净值 `2.3450 USD` 属于 12 月 9 日，两行分别标出日期，折溢价为 `+0.21%`。 |
| 缺价与历史记录 | 缺净值、缺收盘价或两者全缺时，相应价格为「—」，悬浮显示「暂无价格」，折溢价也为「—」。即使有 IOPV，缺失的净值仍为空。接口窗口内第 30 个自然日的净值可见，更早及未来的记录均排除。历史零净值保留四位小数和日期，折溢价为空。 |
| 精度与版式 | 独审以 Decimal 对照 6,121 组计算。净值 `2.0000` 与收盘价 `1.9999` 的折价为 `-0.01%`。收盘价 `99999999.9999`、净值 `0.0001` 时为 `+99999999999800.00%`。在 320、360、375 和 390 像素宽度下核对长名称、美元报价和该百分比，文字均在头部卡片范围内。 |
| 入口与账本 | 从总览下钻后刷新可继续读取报价，另测点段、斜线、内嵌换行、加号、中文及 `sync` 等代码。退出后切换到空账本，相同资产展示同一组公开价格，持仓和交易均为空。读取前后逐条核对 24 条价格，原账本的两笔历史交易仍可读取。 |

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

### 步 3 验收记录

2026-12-14，第二轮独立代码复核通过。详情接口在原有持仓字段上追加未舍入的定点十进制字符串基础，前端先跨渠道汇总原精度金额，再按偶数舍入展示金额和百分比。浏览器验收由实施方在隔离 Chrome 159/CDP 环境完成；独立复核方未能启动自己的 Chrome，因此以下浏览器结果不是复核方独立复现。

| 场景 | 实测结果 |
|---|---|
| 跨渠道合计与精度 | 登录后从总览下钻，两个渠道合计持仓成本 4,000 元、市值 4,350 元、持仓收益 350 元，持仓收益率 8.75%。汇总使用接口返回的未舍入基础，避免逐行舍入后的累计误差；金额及收益率的中点均按 ROUND_HALF_EVEN 处理。 |
| 三种收益率与成本标签 | 明细按渠道、场所分行，展示各行持仓收益率和累计收益率；合计区展示持仓收益率、自建账起累计收益率及 API 提供的资产年化收益率，并标注计算口径。成本价列表示原币摊薄单价，合计列明确标为人民币「持仓成本」。 |
| 缺价与空仓 | 缺价时保留份额和成本，不拼出不完整的市值、收益合计或收益率；表格提示缺价/缺汇率原因。无持仓账户显示空状态。账户切换后只读当前登录用户的持仓数据。 |
| 账务回归与兼容 | 后端回归覆盖部分赎回及费用、成对转移、初始持仓的建账前历史已实现收益。原有舍入字段继续提供，新增字段只补充跨行计算所需的精确基础；负数、科学计数法和极小外币数值可安全处理，零成本收益率为空。 |
| 页面操作与窄屏 | 从已登录总览进入详情并返回，持仓摘要可用；375px 宽度下摘要卡片纵向排列，明细表可横向滚动。 |
| 自动化检查 | 本步范围后端 8 项、前端 34 项测试通过；生产构建、lint 和 vue-tsc 通过。 |

年化收益率仍由既有详情接口按 canonical 算法提供，沿用其按场所舍入口径；本步仅展示该值，不调整年化计算规则。缺价导致估值不完整时，本组件不推算部分合计收益率。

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

### 步 4 验收记录

2026-12-14，在隔离 PostgreSQL `test_fund_pooling` 和 Django 提供的生产前端构建中完成真实 HTTP 与 headless Chrome/CDP 验收。

| 场景 | 实测结果 |
|---|---|
| 区间 API | 已登录请求 `A64RNG1` 的 nav 与 close、1 个月及 3 个月区间，分别返回按日期升序排列的 4 条实际记录；价格类型不同，数据各自匹配。更早的空区间返回 `[]`。未登录返回 403，缺参数、非 `YYYY-MM-DD`、不支持的 kind 和倒置日期返回 400，未知代码返回 404。特殊代码使用 `asset-prices/?code=…` 查询路由可用。 |
| 页面入口与交互 | 在 Chrome 中从登录页进入总览，点击持仓行进入 `/assets/A64RNG1`。上市资产显示净值/收盘价和 4 个范围按钮；切换到收盘价、近 3 月、近 1 年及全部时均重新请求并绘制折线，折线数据随价格类型变化。 |
| 场外与空态 | `/assets/A64OTC1` 只显示 4 个时间范围按钮并绘制 3 条净值记录；无价格资产 `/assets/A64EMPT1` 显示「暂无价格数据」。 |
| 自动化检查 | 资产详情后端模块 11 项测试、前端 36 项测试、Vue 类型检查、Ruff、生产构建通过。OpenAPI schema 校验 0 个错误，保留 8 条枚举命名警告。Python mypy 仅报告既有 `portfolio/asset_detail.py` 的 Decimal `to_representation` 参数签名不兼容；本节新增代码无 mypy 错误。 |

可复核文件保存在本机临时目录：后端测试输出 `/private/tmp/asset64-backend-tests.log`，真实 HTTP 输出 `/private/tmp/asset64-http-acceptance.log`，Chrome/CDP 页面及 API 请求记录 `/private/tmp/asset64-cdp-acceptance.json`，生产图表截图 `/private/tmp/asset64-chart.png`。测试账本保留在 `test_fund_pooling`，未触碰正式账本。

独立复审于 2026-12-14 通过。复核方因沙箱拒绝 localhost PostgreSQL 连接，未重跑后端测试；检查了 11 项后端测试日志、真实 HTTP/CDP 记录、截图和新增查询代码，并重跑通过前端 36 项测试。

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

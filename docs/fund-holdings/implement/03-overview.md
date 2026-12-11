# 实施文档 3. 总览页

> **本份学什么**：DRF 列表视图的分页 (`PageNumberPagination`) 与自定义排序、
> Vue 的 `composable`（组合式函数）封装数据请求与状态管理、
> `computed` 派生数据、`<table>` 的 sticky 表头/表尾实现、
> 后端的 `aggregate` 与 `annotate` 做跨行计算。
>
> 前置知识：02-models 的模型已建好，01-page-frame 的 Vue 骨架已搭好。

> 基础总览使用现有模型及结算命令。按新规则复验估值时依赖 02.5 步 5 的按日取价与重放，可使用已存行情。
> 首次运行时快照表为空，`daily_gain` 与 `daily_gain_pct` 返回 null 为预期行为。

> 状态：待实施 | 对应设计：§三（总览）、架构 §3.8/3.10/4.2/4.3/5.5
>
> 每一组「后端→前端」是一个可独立验证的交付单。总览的合计、排序、分页全部走服务端。

---

## 步 1：总览接口

**后端**：
1. `views.py` 加 `SummaryView`，序列化返回：`total_market_value`、`daily_gain`、`daily_gain_pct`、`total_gain`、`total_gain_pct`、`cost_basis`、`in_transit`、`holding_days`、`annualized_return`（可 null）、`price_as_of`、`fx_as_of`、`price_missing`、`fx_missing`
2. 今日涨跌读取快照差分。按架构 §3.8 取最近的前序快照作基准，缺少基准或前序估值缺数据时，`daily_gain` 与 `daily_gain_pct` 返回 null 并给出原因。
3. 总资产 = 各持仓 CNY 市值合计；已清仓不计入
   - 总览与持仓行共用 02.5 步 5 的价格到期规则。沿用旧价的持仓显示实际价格日期；达到缺价条件时进入缺价计数。
   - 指标条的 `total_gain_pct` 按架构 §4.2 汇总组合的收益和累计投入成本后计算。已清仓交易仍参与累计收益率计算。`cost_basis` 继续表示剩余持仓成本。
4. 路由：`/api/portfolio/summary/`

**前端**：
1. `api/portfolio.ts` 加 `fetchSummary(): Promise<Summary>`
2. `composables/useSummary.ts` 封装，60 秒定时刷新

**验证**：用 curl 调用接口，返回字段齐全；无持仓时总资产为 `"0.00"`。

**年化收益验收**　持有 1,000 元满一年且市值持平，最后一天另付 500 元申购尚未确认。组合年化收益为 0%。确认后转入份额，失败则转为应退款，两种情况下均只计算一次。与 06 步 1 共用按账本范围选择现金流、市值和在途金额的实现。

**部分赎回验收**：仅持有一只基金，买入 100 份共 1,000 元，无手续费。卖出 50 份实收 600 元，剩余 50 份市值 550 元。指标条与持仓行的累计收益率均应为 15%（累计收益 150 元 ÷ 累计投入 1,000 元），持仓收益率为 10%（浮盈 50 元 ÷ 剩余成本 500 元）。

**历史收益验收**：仅录入一只基金，初始成本 1,000 元、历史已实现收益 200 元。随后现金分红 50 元，期末市值仍为 1,000 元。持仓行的已实现收益和总览的「累计收益」均为 250 元；持仓行与总览的「自建账起累计收益率」均为 5%（50 ÷ 1,000）。同步修正现有建账收益用例中 −15% 的预期。

**红利再投验收**：以 1,000 元买入 100 份，分红前每份净值 11 元。每份分红 1 元，100 元红利全部按除息后净值 10 元再投，新增 10 份。无手续费及其他价格变动时，持仓变为 110 份，市值仍为 1,100 元，剩余成本和累计投入成本均为 1,000 元，自建账起累计收益率仍为 10%。该笔再投的净流入为零。

---

## 步 2：持仓接口（分页、排序、totals）

**后端**：
1. `views.py` 加 `PositionListView`：分页、排序、按 `group=asset|channel` 分组
2. 返回 `Paginated` 结构，额外附 `totals`（全量合计，不受分页影响，含 `missing_price`/`missing_fx`）
3. 排序白名单：`market_value`、`holding_gain`、`holding_gain_pct`、`asset_name`、`shares`、`channel_name`；默认 `-market_value`
4. `include_zero` 参数：false 时过滤 0 份额
5. 每行字段按契约 §5.5（含 `venue`、`currency`、`cost_per_share`、`remaining_cost`、`remaining_cost_original`、`cost_fx_rate`、`cumulative_gain_pct` 等）
   - 更新持仓计算、序列化与前端类型，使 `fee_total` 可空，并返回 `missing_fee_count`。按该行归属的有效成交汇总已知费用和缺失笔数。每张赎回成交回单只统计一次，原申请和仍待办理的余量不另计。按资产合并渠道时合并底层金额与笔数。明确的零费用参与已知费用统计。
6. 场所用胶囊标签：`venue=exchange` 显示「场内」，`otc` 显示「场外」
7. 路由：`/api/portfolio/positions/`

**前端**：
1. `api/portfolio.ts` 加 `fetchPositions(params): Promise<PositionsResponse>`
2. `composables/usePositions.ts` 封装：排序与分页全部走服务端；暴露 `setSort(column)` 按列名映射到 `ordering` 参数（资产→asset_name、份额→shares、市值→market_value、收益→holding_gain、收益率→holding_gain_pct、渠道→channel_name；类型、场所、成本价不可排序）；空列表走空状态
3. 返回时从 sessionStorage 恢复筛选、排序与滚动位置（写入逻辑见 06-asset-detail 步 7，本步只做读取）

**验证**：`?ordering=market_value` 按市值降序；`?page=2` 翻页后 totals 不变；`group=channel` 返回渠道分组行。

---

## 步 3：指标条区域

**后端**：已由步 1 提供。

**前端**：
1. 创建 `components/overview/SummaryStrip.vue`：一张卡片六格，总资产 34px 最大，其余 21/19px；`tabular-nums` 右对齐；数据来自 `useSummary`
2. 指标条下方显示「价格更新至 · 汇率更新至 · 上次刷新 HH:MM」
3. 缺汇率时追加黄条提示并可跳设置页
4. 窄屏折两行

**验证**：指标条数字与 curl 返回一致；60 秒后自动刷新。

---

## 步 4：持仓表格

**后端**：已由步 2 提供。

**前端**：
沿用旧价时，在该持仓价格旁显示实际价格日期。触及缺价条件时，该行价格和市值显示「—」，合计区同步计入缺价只数。

1. 创建 `components/overview/PositionTable.vue`：标准 `<table>`，表头 sticky top、合计行 sticky bottom；表头 11.5px 次要色；行高约 40
2. 数字列右对齐、`tabular-nums`；涨跌用颜色 + 正负号 + 箭头三重编码
3. 表头可点击排序（调 `setSort`），当前列显示箭头
4. 场所列用浅色胶囊标签
5. 行点击进入 `/assets/{code}`；合计行显示市值、收益、收益率，只数旁标注缺价/缺汇率计数
6. 工具栏：左侧「按资产/按渠道」切换（调 `viewMode`），右侧「显示已清仓」「列设置」「记一笔」
7. 「累计手续费」列按缺失笔数展示。验收时，两笔已知费用为 2 元、3 元，另一笔未提供，应显示「已知 5.00 元（1 笔未提供）」。第三笔明确免收时显示「5.00 元」，三笔全部未知时显示「未提供（3 笔）」。显示方式不参与收益计算。

**验证**：切换排序，表头箭头变化，数据按新顺序排列；「按渠道」分组正常；合计不随翻页变。

**注意**：`missing_price`/`missing_fx` 在价格同步未实现前退化为 0。外币持仓且 `fx_rate` 缺失时 `market_value` 返回 null、`missing_fx` 置 true；价格正常的行正常计算市值与合计。

---

## 步 5：列设置面板

**后端**：无。

**前端**：
1. 创建 `components/overview/ColumnSettings.vue`：弹出面板，每列一个开关 + 拖拽排序
2. 默认 9 列开、其余关；开关即时生效，拖拽顺序存 localStorage
3. 「重置」恢复默认

**验证**：关闭「收益率」列，表格该列消失；刷新后顺序保持。

---

## 步 6：记一笔浮层（基础）

**后端**：端点已由 02.5-shared-infra 提供；RecordEntry 具体表单逻辑在 04-transactions 步 1 补全，本步仅做骨架。

**前端**：
1. 创建 `components/overview/RecordEntry.vue`：Teleport to body，遮罩 + 白色面板；类型下拉驱动后续字段变化
2. 先只做类型选择与表单骨架，具体字段逻辑在「交易」文档补
3. 右下角 FAB 按钮触发；浮层关闭时重置表单

**验证**：点右下角「+」浮层出现，点遮罩关闭，类型下拉可切。

---

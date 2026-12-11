# 实施进度

> 更新：2026-12-12 | 共 9 份实施文档、65 个步骤

---

## 进度总览

| 文档 | 步骤数 | 完成 | 状态 |
|---|---|---|---|
| `01-page-frame` | 6 | 6 | ✅ 已完成 |
| `02-models` | 10 | 10 | ✅ 原计划已完成；新增模型需求另列于下方 |
| `02.5-shared-infra` | 6 | 4 | 进行中 |
| `03-overview` | 6 | 3 | 步 1、2、4 待按新估值与折算规则复验 |
| `04-transactions` | 7 | 0 | ⬜ 未开始 |
| `05-sips` | 7 | 0 | ⬜ 未开始 |
| `06-asset-detail` | 7 | 0 | ⬜ 未开始 |
| `07-settings` | 9 | 0 | ⬜ 未开始 |
| `08-mobile` | 7 | 0 | ⬜ 未开始 |

## 实施与验收顺序

| 可先开展的工作 | 接入时机与验收条件 |
|---|---|
| 新规则所需的模型增量 | 接在已有迁移 0003 之后。产品规则、有效申请日及延期余量取消供交易确认使用，价格披露规则与快照行情依赖供估值回补使用。在空库和带既有流水的库各验一次。 |
| 04 步 1 基础录入、步 2 流水查询 | 复用现有资产与渠道。步 1 实现共用写入锁和历史份额校验，后续确认、撤销及转移使用同一入口。 |
| 05 步 1 计划查询、07 步 6 区间重算 | 查询可用已有计划和交易记录；重算可用已存行情和按日结算。分别在 04 的定投补记、历史补录场景验收前接通。 |
| 02.5 步 4 行情接入、步 5 估值回补 | 外部来源按真实样本独立验收；估值、快照及 03 总览复验可先用已知价格和汇率。所有真实源及缺数回补通过后再验收自动行情。 |

---

## `01-page-frame` — 页面框架

| 步 | 内容 | 状态 | 备注 |
|---|---|---|---|
| 1 | 顶栏布局 | ✅ | AppTopbar.vue + SVG 图标 + 用户菜单 + 移动端底部导航；同步改了 App.vue 外壳、.app-layout/.app-main/.page 布局类、index.html 品牌（资产账本）；服务状态页移至 /status（需登录、bare 外壳整页居中）；/ 为总览空白页（03-overview 填充） |
| 2 | 路由与守卫 | ✅ | 9 条路由（含 /status bare）+ 登录守卫 + chunk 404 自动刷新 |
| 3 | 六个页面壳 | ✅ | 7 个 View（含 StatusView）；分析页显示占位文案 |
| 4 | 全局样式令牌 | ✅ | slate 色板（浅/深）+ 涨跌色 + 提示色；去掉 body 渐变 |
| 5 | 通用组件 | ✅ | 虚线框空状态（title + slot）+ 黄条报错（可关闭） |
| 6 | types/portfolio.ts 与 api/portfolio.ts 空壳 | ✅ | 10 个 interface + 14 个 API 函数签名（每个标注了由哪份文档实现） |

## `02-models` — 数据模型

| 步 | 内容 | 状态 | 备注 |
|---|---|---|---|
| 1 | 创建 app 并注册 | ✅ | 容器内 `python -m django startapp portfolio` + settings 注册；已通过 `check` |
| 2 | Asset | ✅ | 基金字典、市场、币种及场内标记已迁移 |
| 3 | AssetPrice | ✅ | FK PROTECT + Decimal(12,4) + UniqueConstraint(asset,date,kind) |
| 4 | FxRate | ✅ | Decimal(18,6) + UniqueConstraint(base,quote,date)；只存单向 |
| 5 | Channel | ✅ | FK CASCADE + UniqueConstraint(user, is_default=True) |
| 6 | Transaction | ✅ | 已支持未知份额、申购确认金额、失败日期、赎回净款、分次成交回单和定投操作记录 |
| 7 | SIPPlan | ✅ | 已关联交易，并存储计划最近恢复日 |
| 8 | DailySnapshot / UserSettings / TradingHoliday | ✅ | 每用户每日快照、同步设置及节假日模型已建 |
| 9 | Admin 注册 | ✅ | 9 个 ModelAdmin + autocomplete_fields + date_hierarchy |
| 10 | 迁移 | ✅ | 0001–0003 已覆盖基础模型、成交回单和定投操作历史 |

**原阶段交付后的新增需求**　产品确认与披露规则、场外有效申请日、延期赎回余量取消记录、快照依赖的待补行情均待实施，对应的增量迁移及旧库兼容验证也待完成。详见[模型增量计划](02-models.md#新增模型需求)。

## `02.5-shared-infra` — 共享基础设施

| 步 | 内容 | 状态 | 备注 |
|---|---|---|---|
| 1 | 资产搜索与新建接口 | ✅ | AssetListCreateView + AssetSearchSelect + API 封装 |
| 2 | 渠道 CRUD 接口 | ✅ | ChannelListCreateView + ChannelDetailView + ChannelSerializer |
| 3 | 交易日历工具函数 | ✅ | is_trading_day(market,date) + CN(chinesecalendar) + US(NYSE规则) |
| 4 | 价格与汇率同步端点 | 进行中 | 现为接口骨架。基金试接 AKShare，USD/CNY 估值试接欧洲央行参考汇率。覆盖、日期、精度及失败处理待实测 |
| 5 | 每日结算命令 | 进行中 | 已支持历史现金流与按日重算。连续第三次价格逾期、回补重算和延期余量取消的历史重放待验收 |
| 6 | 共享 UI 组件 | ✅ | AssetSearchSelect（防抖搜索）+ ChannelDropdown（过滤未归档） |

## `03-overview` — 总览

基础总览已交付。步 1、2 复核估值缺口和折算成本，步 4 复核沿用旧价时的逐行日期提示。

| 步 | 内容 | 状态 | 备注 |
|---|---|---|---|
| 1 | 总览接口 | 待复验 | SummaryView(APIView) + @extend_schema + /api/portfolio/summary/ + fetchSummary + useSummary(60s 轮询)；空态返回全零/null；评审修复：Case/When 算净份额、场内close/场外nav取价、批量查询防N+1、缺价/缺汇率计入计数、SummarySerializer 声明 schema；后续修订：改用 calculate_positions 与持仓表格共用一套算法（消除 ¥0.01 分位偏差）、暴露 daily_gain_reason、PositionTotals 增加 realized_gain 并修正跨渠道重复计算 |
| 2 | 持仓接口 | 待复验 | 渠道内重放后按资产与场所合并；渠道分页返回整组小计；清仓行保留历史投入与收益 + PositionSerializer + PositionPagination(totals) + PositionListView + OpenApiParameter + /api/portfolio/positions/ + fetchPositions 带 query string + usePositions (排序映射/sessionStorage恢复/分页) |
| 3 | 指标条区域 | ✅ | SummaryStrip.vue：3×2 六格卡片，总资产 40px、数值贴右下角，涨跌上下两行（百分比在上/金额在下），涨跌色/汇率缺失提示/上次刷新 HH:MM/骨架屏/窄屏折两列；今日涨跌为空时展示灰色小字原因；review 通过 |
| 4 | 持仓表格 | 待复验 | PositionTable.vue：9 列 + sticky 表头/合计行 + 场所胶囊 + 涨跌三编码 + 排序箭头 + 按资产/按渠道切换 + 显示已清仓 + 分页；review 修复：持仓收益排序映射 + 暗色模式遮罩；合计行改由列定义驱动，`totals: false` 的累计收益率/成本价列留空对齐 |
| 5 | 列设置面板 | ✅ | ColumnSettings.vue：弹出面板 + 15 列开关 + HTML5 拖拽排序 + 重置；useColumnSettings composable（模块级单例 ref 共享状态 + localStorage 持久化）；PositionTable 重构为 visibleColumns 驱动；review 修复：settings ref 从函数作用域提升为模块级单例 |
| 6 | 记一笔浮层（基础） | ✅ | RecordEntry.vue：FAB 右下角固定 + Teleport 浮层 + 6 种交易类型下拉驱动不同表单骨架（字段全 disabled，仅类型可选择）；defineExpose 暴露 open() 供 PositionTable 工具栏按钮触发；遮罩关闭重置表单；review 通过，15 项全 PASS |

## `04-transactions` — 交易

分次赎回新增的延期后取消结果依赖[模型增量计划](02-models.md#新增模型需求)中的结案记录。步 4 用历史撤销和补位核对复验步 1 的共用份额校验。

| 步 | 内容 | 状态 | 备注 |
|---|---|---|---|
| 1 | 创建交易接口 | ⬜ | 可空份额模型已就绪，创建接口和表单待接入 |
| 2 | 交易列表接口 | ⬜ | 分页 + 筛选 + source 过滤 |
| 3 | 确认接口 | ⬜ | 场外买入支持全额、部分确认及已扣款后申购失败，失败日全额应退并释放名额。场外赎回按各次回单净款记现金流和收益，费用未提供时可凭净款确认。余量取消时释放、延期时继续占用。整笔失败保留原申请，失败日释放占用。模型和重放已接入，确认接口待实施，见 02 步 6、02.5 步 5 与 04 步 3 |
| 4 | 撤销与恢复原笔 | ⬜ | 转移连带撤销。误作废定投恢复原笔，补位冲突按账单三选一核对 |
| 5 | 待确认区接口与前端 | ⬜ | 独立请求 + 限高 5 条 |
| 6 | Transfer 接口与前端转移表单 | ⬜ | 持仓、总览及快照重放已通过历史补录后的成对成本结转测试，含外币连续转移。写入接口、表单及与赎回并发的验收待实施。 |
| 7 | 交易详情与 PATCH/DELETE 端点 | ⬜ | 手动待确认交易可改、可删。待确认定投可单独更正本笔实扣金额 |

## `05-sips` — 定投

| 步 | 内容 | 状态 | 备注 |
|---|---|---|---|
| 1 | 定投列表接口 | ⬜ | 分页 + 推导字段 |
| 2 | 计划卡片 | ⬜ | 四行卡片 + 状态与操作 |
| 3 | 新建/编辑计划的请求体与浮层 | ⬜ | SIPPlanForm + daily 条件字段 |
| 4 | 暂停/恢复/结束的 PATCH 与操作按钮 | ⬜ | 按钮按状态变化 |
| 5 | 卡片推导字段与期次状态标注 | ⬜ | 顺延/跳过/未执行 + 到期未确认 |
| 6 | 定投生成调度（后端专项） | ⬜ | crontab + generate_sip_orders |
| 7 | 交易日历超出覆盖年份提示 | ⬜ | calendar_expired 标志 |

## `06-asset-detail` — 资产详情

| 步 | 内容 | 状态 | 备注 |
|---|---|---|---|
| 1 | 资产详情接口 | ⬜ | 资产 + 价格 + 持仓 + 最近交易 |
| 2 | 头部数据区 | ⬜ | 净值 / 收盘价 / 折溢价 |
| 3 | 持仓摘要区 | ⬜ | 三收益率 + 成本价标签 |
| 4 | 价格区间接口与走势图 | ⬜ | /api/portfolio/assets/{code}/prices/ + SVG 折线 |
| 5 | 手工填价格与价格列表 | ⬜ | POST/DELETE + 自动/手工标记 |
| 6 | 最近交易时间线 | ⬜ | 10 条 + 跳交易页带筛选 |
| 7 | 返回按钮保留来源状态 | ⬜ | URL 参数 + sessionStorage |

## `07-settings` — 设置

| 步 | 内容 | 状态 | 备注 |
|---|---|---|---|
| 1 | 渠道列表与新建接口 | ⬜ | 后端引用 02.5，前端做表格 |
| 2 | 渠道改名、设默认、归档接口 | ⬜ | 同上 |
| 3 | 渠道删除接口（引用检查） | ⬜ | 交易 + 定投计划引用检查 |
| 4 | UserSettings 读写接口与数据源卡片 | ⬜ | 开关 + 同步时间 + 立即同步 |
| 5 | 手工汇率接口与弹窗 | ⬜ | POST/DELETE /api/portfolio/fx-rates/ |
| 6 | 快照区间重算接口与入口 | ⬜ | /api/portfolio/snapshots/recalculate/ |
| 7 | 数据导出与清空接口 | ⬜ | CSV 导出。清空个人账本保留全部共享价格和汇率（含手工录入），见 07 步 7 的双账本验收。 |
| 8 | 外观设置 | ⬜ | 明暗 + 绿涨红跌 |
| 9 | 提醒占位卡片 | ⬜ | 仅文案 |

## `08-mobile` — 移动端

| 步 | 内容 | 状态 | 备注 |
|---|---|---|---|
| 1 | 顶栏移动端适配与底部导航 | ⬜ | 隐藏多余元素 + 四 tab 固定 |
| 2 | 指标条移动端降级 | ⬜ | 折两行 + 「更多」收起 |
| 3 | 持仓表格折卡片 | ⬜ | 名称 + 场所 + 市值 + 收益率 |
| 4 | 记一笔浮层变全屏 | ⬜ | 全屏 + 底部固定提交 |
| 5 | 列设置移动端降级 | ⬜ | 只保留开关 |
| 6 | 底部四 tab 与桌面入口映射 | ⬜ | 总览/交易/定投/设置 |
| 7 | 安全区域适配 | ⬜ | safe-area-inset-bottom |

---

## 约定

- 完成一个步骤后把 ⬜ 改成 ✅，并在备注里记一句关键结果或踩坑
- 每完成一整份文档，把顶栏进度总览里的对应行也勾上
- 遇到步骤间有依赖但顺序跨了文档时（如 04 依赖 02.5），在备注里标注「⚠ 需先完成 xx-xx 步 xx」

---

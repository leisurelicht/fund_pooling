# 实施文档 1. 页面框架与路由

> **本份学什么**：Vue 单文件组件 (\`.vue\`) 的结构、
> `RouterLink` + `vue-router` 的路由与守卫、`<script setup>` 组合式 API 的写法、
> CSS 自定义属性 (CSS variables) 做主题切换、单色 SVG 图标组件。
>
> 前置知识：HTML/CSS/JS 基础即可。

> 状态：待实施 | 对应设计：§二（布局与导航）
>
> 步骤顺序即实施顺序，不可跨；验证方式可直接操作。

---

## 步 1：顶栏布局

**后端**：无，纯前端。

**前端**：
1. 创建 `components/app/AppTopbar.vue`：品牌（Logo + 名称 `资产账本`）、五个导航项（图标 + 文字）、右侧用户区（头像 + 用户名 + 退出菜单）
2. 导航项用单色线性 SVG 图标（24 视窗、1.75 描边、`currentColor`），不用 emoji
3. 当前页高亮：主色文字 + 底部 2px 主色下划线（`::after`）
4. 重写 `App.vue`：挂载顶栏，顶栏 `position: sticky; top: 0`，内容区 `class="app-main"`
5. 样式文件：顶栏高 56px、底部 1px 边框；内容区 `max-width: 1280px; margin: 0 auto; padding: 28px 40px 40px`

**验证**：登录后看到顶栏 Logo、五个入口、右侧头像；点「退出登录」回到登录页。

---

## 步 2：路由与守卫

**后端**：无。

**前端**：
1. 更新 `router/index.ts`：六条路由（`/login` 公开，`/` `/transactions` `/sips` `/analysis` `/settings` `/assets/:code` 需登录）
2. 登录守卫：未登录跳 `/login?redirect=<原地址>`，已登录访问 `/login` 跳首页
3. 为 `/analysis` 启用与总览相同的登录守卫，查询参数记录分析区间
4. 保留分块加载失败时自动刷新的 `onError` 逻辑

**验证**：未登录点任何链接都跳到登录页；登录后各路由可切，分析页显示收益记录或尚未日结的说明。

---

## 步 3：六个页面壳

**后端**：无。

**前端**：
1. 清空 `views/HomeView.vue`：改为只有 `<h2>总览</h2>` 的空页（后续步实现）
2. 新建 `TransactionsView.vue`、`SipsView.vue`、`AnalysisView.vue`、`SettingsView.vue`、`AssetDetailView.vue`，每个都是 `<h2>` 标题 + 说明文字的空壳
3. `AnalysisView.vue` 从 `api/analytics.ts` 读取走势与月度合计，区分加载、失败、无记录和有历史四种状态。
4. `AssetDetailView.vue` 接收路由参数 `code` 并显示

**验证**：五个导航项均可点击，各页面不报错。

---

## 步 4：全局样式令牌

**后端**：无。

**前端**：
1. 整理 `style.css`：只保留 CSS 变量（slate 色板、涨跌色、提示色、顶栏高度、正文字号），删除旧 `.sidebar` 与 `--sidebar-width` 变量
2. 确保深色模式变量与浅色一一对应
3. 确保 `body` 为纯色背景（`var(--bg)`），无渐变
4. 公共类保留 `.app-layout` `.app-main` `.page` `.app--plain` `.primary-button` `.ghost-button`

**验证**：浅色/深色模式颜色正常，无遗留的侧栏变量导致控制台报错。

---

## 步 5：通用组件

**后端**：无。

**前端**：
1. 创建 `components/shared/EmptyState.vue`：虚线边框 + 标题 + 描述，无图标
2. 创建 `components/shared/ErrorBanner.vue`：顶部黄条，一条可读文案 + 关闭按钮

**验证**：组件可正常引入，分析和各空壳页可套用。

---

## 步 6　前端接口和类型

持仓、总览和资产详情通过 `types/portfolio.ts` 和 `api/portfolio.ts` 汇总。账本统计和清空使用 `dataManagement.ts`，收益分析使用 `analytics.ts`，各自维护类型与请求。交易页、全局记账和设置导出直接使用 `types/transactions.ts` 与 `api/transactions.ts`。同步任务直接使用 `types/quoteSync.ts` 和 `api/quoteSync.ts`。渠道、共享行情、定投、快照和账号偏好分别使用各自模块。各应用共用 `api/client.ts` 处理请求和会话。

**验证**：`vue-tsc -b` 通过，类型文件不报错。

---

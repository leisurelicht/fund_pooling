# 会话接入与浏览器回归

登录方式与权限边界见[账号设计](accounts-auth-design.md#35-接口)。
网页中的受保护请求使用 [ledger.ts](../../frontend/src/api/ledger.ts) 和
[client.ts](../../frontend/src/api/client.ts) 处理账号核对、会话 Cookie 和 CSRF。

## 直接调用接口

1. 请求 `GET /api/auth/csrf/`，保留 Cookie。调用 `POST /api/auth/login/` 时，
   在 `X-CSRFToken` 中传入令牌，请求体使用 `username` 和 `password`。用户名字段也接受邮箱。
2. 从登录响应的 `user.id` 取得账号编号。已有会话且尚不知道编号时，可先请求
   `GET /api/auth/me/`。登录会轮换 CSRF 令牌，后续写入要使用更新后的 `csrftoken`。
3. 继续使用会话 Cookie，为每次受保护请求固定发起操作时的账号，例如 `X-User-Id: 42`。
   读取、下载、共享行情和退出登录都要携带编号。写入还需 `X-CSRFToken`。
   查询 `/api/core/system/` 另需管理员权限。
4. 收到 `403` 且错误码为 `session_user_changed` 时，立即停止原操作，确认当前账号后再发起新操作。
   不要换用新编号自动重试旧请求。原因见[多标签页账号校验](accounts-auth-design.md#38-多标签页账号校验)。

容器环境忘记本地账号密码时，可在仓库根目录执行
`docker compose exec web python manage.py changepassword 用户名`，将“用户名”换成实际登录名。

## 多标签页账号切换回归

按[本地开发指南](../development/development-implement.md#首次配置)准备依赖和数据库连接。
数据库用户需要有建库权限。无需手工迁移、创建测试账号或启动 Web 容器和 Vite。

在仓库根目录运行以下命令。已有 Google Chrome 或 Playwright Chromium 时，跳过浏览器安装步骤。

```bash
make dev-db
(cd frontend && npm exec -- playwright-core install chromium)
make test-e2e
```

[Django 测试](../../backend/accounts/tests/browser.py)构建临时前端，使用独立的 PostgreSQL 测试库
和随机端口。每个场景都创建甲、乙两个账号。[浏览器脚本](../../frontend/tests/e2e/session-tabs.mjs)
优先使用 Playwright Chromium，找不到时使用本机 Google Chrome。

| 场景 | 通过条件 |
| --- | --- |
| 通知正常 | 甲退出后，十个旧标签页在乙登录前主动复核并隐藏账本 |
| 浏览器不支持通知 | 禁用 `BroadcastChannel` 后，旧页读取、写入、导出、清空、重算和退出都被拒绝 |
| 通知丢失 | 通道已创建但未送达消息，旧请求仍携带甲的编号，服务端返回 `403 session_user_changed` |
| 页面启动期间切换账号 | 暂停入口脚本并登录乙，恢复后仍用甲的编号核对会话 |

测试还会验证乙能正常管理渠道和退出，并核对原渠道、偏好和快照状态。
测试结束后框架清理临时构建和测试库。`make test` 与前端 `npm test` 均不包含这组回归。

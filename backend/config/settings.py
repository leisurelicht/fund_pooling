"""Fund Pooling 的 Django 配置。

所有可变配置都通过环境变量注入：
- 本地开发：自动加载项目根目录的 `.env`
- 容器部署：由 docker compose 注入环境变量
"""

import os
import sys
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

# backend/ 目录
BASE_DIR = Path(__file__).resolve().parent.parent
# 仓库根目录
PROJECT_DIR = BASE_DIR.parent

# 本地开发时读取根目录 .env；容器内文件不存在，会静默跳过
load_dotenv(PROJECT_DIR / ".env")

# `manage.py test` 运行期间放宽限流：测试会反复调用登录接口，
# 累计计数会误触 429。生产/开发运行不受影响。
TESTING = "test" in sys.argv

# Tests drain the same durable queue explicitly so background connections never
# outlive their test database. The worker integration test enables dispatch.
SNAPSHOT_REBUILD_ON_COMMIT = not TESTING


def env(key: str, default: str = "") -> str:
    """读取环境变量，空字符串视为未设置。"""
    value = os.environ.get(key)
    return default if value is None or value.strip() == "" else value


def env_bool(key: str, default: bool = False) -> bool:
    """读取布尔型环境变量（1/true/yes/on 视为真）。"""
    return env(key, str(default)).strip().lower() in {"1", "true", "yes", "on"}


def env_list(key: str, default: str = "") -> list[str]:
    """读取逗号分隔的环境变量并返回列表。"""
    return [item.strip() for item in env(key, default).split(",") if item.strip()]


def env_int(key: str, default: int) -> int:
    """读取整型环境变量，非法值回退到默认值。"""
    try:
        return int(env(key, str(default)))
    except ValueError:
        return default


# ---------------------------------------------------------------------------
# 基础
# ---------------------------------------------------------------------------
APP_VERSION = env("APP_VERSION", "0.1.0")

INSECURE_SECRET_KEY = "django-insecure-dev-only-change-me"
# 生产 SECRET_KEY 的最小长度（token_urlsafe(50) 约 68 字符）
MIN_SECRET_KEY_LENGTH = 32
SECRET_KEY = env("DJANGO_SECRET_KEY", INSECURE_SECRET_KEY)
DEBUG = env_bool("DJANGO_DEBUG", True)

# 生产绝不能带着默认/弱 SECRET_KEY 启动：泄露后可伪造任意会话与 CSRF token。
# 这里选择启动即失败（fail-closed），而不是静默降级成不安全配置。
if not DEBUG and (SECRET_KEY == INSECURE_SECRET_KEY or len(SECRET_KEY) < MIN_SECRET_KEY_LENGTH):
    raise ImproperlyConfigured(
        "DJANGO_SECRET_KEY 未设置或强度不足，拒绝以生产模式启动。"
        '请生成随机密钥并更新 env：python3 -c "import secrets; print(secrets.token_urlsafe(50))"'
    )

# 生产环境务必通过 DJANGO_ALLOWED_HOSTS 显式指定域名
ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", "*" if DEBUG else "")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.postgres",
    # 第三方
    "corsheaders",
    "rest_framework",
    # 接口文档：sidecar 提供 Swagger UI / Redoc 的静态资源，避免依赖公网 CDN
    "drf_spectacular",
    "drf_spectacular_sidecar",
    # 业务
    "core",
    "accounts",
    "preferences",
    "channels",
    "market_data",
    "snapshots",
    "sips",
    "transactions",
    "quote_sync",
    "portfolio",
    "data_management",
    "analytics",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    # 反代（cloudflared / Caddy / Nginx）在回环地址转发的请求，
    # 用真实客户端 IP 覆盖 REMOTE_ADDR，否则日志与限流全部失效
    "core.middleware.RealIPMiddleware",
    # WhiteNoise 紧随 SecurityMiddleware，负责生产环境的静态文件
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "core.middleware.ApiNoStoreMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

# ---------------------------------------------------------------------------
# 数据库（PostgreSQL）
# ---------------------------------------------------------------------------
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": env("POSTGRES_DB", "fund_pooling"),
        "USER": env("POSTGRES_USER", "fund_pooling"),
        "PASSWORD": env("POSTGRES_PASSWORD", "fund_pooling"),
        # 本地开发连 127.0.0.1（compose 已映射端口），容器内由 compose 覆盖为 db
        "HOST": env("POSTGRES_HOST", "127.0.0.1"),
        "PORT": env("POSTGRES_PORT", "5432"),
        "CONN_MAX_AGE": env_int("POSTGRES_CONN_MAX_AGE", 60),
        "OPTIONS": {"connect_timeout": 5},
    }
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# ---------------------------------------------------------------------------
# 认证：支持用户名或邮箱登录
# ---------------------------------------------------------------------------
AUTHENTICATION_BACKENDS = [
    "accounts.auth_backends.EmailOrUsernameBackend",
]

# ---------------------------------------------------------------------------
# 密码校验
# ---------------------------------------------------------------------------
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# ---------------------------------------------------------------------------
# 国际化
# ---------------------------------------------------------------------------
LANGUAGE_CODE = "zh-hans"
TIME_ZONE = env("DJANGO_TIME_ZONE", "Asia/Shanghai")
USE_I18N = True
USE_TZ = True

# ---------------------------------------------------------------------------
# 静态文件 / 前端 SPA
# ---------------------------------------------------------------------------
STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
# 镜像构建时由 Dockerfile 注入前端产物目录，collectstatic 会一并压缩处理；
# 本地开发默认为空
STATICFILES_DIRS = [Path(path) for path in env_list("STATICFILES_DIRS")]
MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"

# 前端构建产物会被复制进 STATIC_ROOT，WhiteNoise 直接提供带压缩的静态资源
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedStaticFilesStorage"},
}

WHITENOISE_MAX_AGE = env_int("WHITENOISE_MAX_AGE", 60 * 60 * 24 * 30)

# ---------------------------------------------------------------------------
# DRF
# ---------------------------------------------------------------------------
REST_FRAMEWORK = {
    "EXCEPTION_HANDLER": "core.api.handle_exception",
    # DRF 的 HTML 错误页会显示当前会话的用户名。开发调试统一使用独立的 Swagger UI。
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework.authentication.SessionAuthentication",
    ],
    # 新增业务接口默认验证登录会话和页面账号。公开入口需显式放行。
    "DEFAULT_PERMISSION_CLASSES": [
        "core.permissions.SameSessionUser",
    ],
    "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.PageNumberPagination",
    "PAGE_SIZE": 20,
    # 限流兜底：匿名请求按 IP 计数；登录接口用 login scope 更严格地限速
    # （scope 定义见 accounts/views.py 的 LoginThrottle）
    "DEFAULT_THROTTLE_CLASSES": [
        "rest_framework.throttling.AnonRateThrottle",
    ],
    "DEFAULT_THROTTLE_RATES": {
        "anon": "10000/min" if TESTING else env("DRF_THROTTLE_ANON", "120/min"),
        "login": "10000/min" if TESTING else env("DRF_THROTTLE_LOGIN", "10/min"),
    },
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
}

# ---------------------------------------------------------------------------
# 接口文档（OpenAPI / Swagger UI）
# ---------------------------------------------------------------------------
# 默认跟随 DEBUG：本地开发可访问，生产（DJANGO_DEBUG=false）自动关闭。
# 留一个独立开关，方便在 DEBUG=false 的预发环境临时开启，而不必打开整个调试模式。
API_DOCS_ENABLED = env_bool("API_DOCS_ENABLED", DEBUG)

SPECTACULAR_SETTINGS = {
    "TITLE": "Fund Pooling API",
    "DESCRIPTION": "基金池持仓管理后端接口。仅在开启 API_DOCS_ENABLED 时暴露。",
    "VERSION": APP_VERSION,
    # 分组顺序与说明。tag 名默认取 /api 之后的第一段（app 名），数组顺序即
    # Swagger UI 的分组顺序（默认不排序）。core 放最前：排障时先看健康检查与
    # 运行环境，业务接口在后。
    "TAGS": [
        {"name": "core", "description": "健康检查、运行环境与 API 索引"},
        {"name": "auth", "description": "账号、会话与第三方登录"},
        {"name": "preferences", "description": "用户外观与行情同步偏好"},
        {"name": "channels", "description": "购买渠道管理"},
        {"name": "market-data", "description": "资产字典、价格和汇率"},
        {"name": "snapshots", "description": "每日快照与收益重算"},
        {"name": "sips", "description": "定投计划与扣款排期"},
        {"name": "transactions", "description": "交易流水、成交与导出"},
        {"name": "quote-sync", "description": "行情同步与任务状态"},
        {"name": "portfolio", "description": "持仓、估值与资产详情"},
        {"name": "data-management", "description": "账本统计与清空"},
        {"name": "analytics", "description": "收益分析"},
    ],
    # 文档页本身匿名可读（只在开发环境注册路由），但仍走默认限流
    "SERVE_PERMISSIONS": ["rest_framework.permissions.AllowAny"],
    "SERVE_AUTHENTICATION": [],
    # SIDECAR：JS / CSS 由 drf_spectacular_sidecar 作为本地静态资源提供，
    # 内网或离线环境下文档页也能正常渲染，且版本随 uv.lock 锁定，不会漂移。
    "SWAGGER_UI_DIST": "SIDECAR",
    "SWAGGER_UI_FAVICON_HREF": "SIDECAR",
    "REDOC_DIST": "SIDECAR",
    # schema 里不出现文档接口自身
    "SERVE_INCLUDE_SCHEMA": False,
    # 多个序列化器的同名字段取值集合不同，显式命名避免组件重名告警
    "ENUM_NAME_OVERRIDES": {
        "HealthStatusEnum": ["ok", "error"],
        "AssetTypeEnum": "market_data.models.Asset.Type",
        "AssetStatusEnum": "market_data.models.Asset.Status",
        "QuoteSourceEnum": "market_data.models.AssetPrice.Source",
        "TransactionTypeEnum": "transactions.models.Transaction.Type",
        "TransactionStatusEnum": "transactions.models.Transaction.Status",
        "TransactionSourceEnum": "transactions.models.Transaction.Source",
        "TransactionVenueEnum": "transactions.models.Transaction.Venue",
        "SIPPlanStatusEnum": "sips.models.SIPPlan.Status",
        "ChannelTypeEnum": "channels.models.Channel.Type",
    },
}

# ---------------------------------------------------------------------------
# 跨域 / CSRF
# ---------------------------------------------------------------------------
CORS_ALLOWED_ORIGINS = env_list(
    "CORS_ALLOWED_ORIGINS",
    "http://localhost:5173,http://127.0.0.1:5173",
)
CORS_ALLOW_CREDENTIALS = True

# 本地开发时前端跑在 Vite（:5173），浏览器发出的 Origin 是 http://localhost:5173；
# 即使请求被 Vite 代理转发到 Django，Origin 头也不会跟着变成 :8000，
# 所以开发模式必须把 Vite 的 Origin 一并加进可信来源，否则登录等 POST 全部 403。
_dev_csrf_origins = "http://localhost:8000,http://127.0.0.1:8000"
if DEBUG:
    _dev_csrf_origins += ",http://localhost:5173,http://127.0.0.1:5173"

CSRF_TRUSTED_ORIGINS = env_list("CSRF_TRUSTED_ORIGINS", _dev_csrf_origins)

# 会话 / CSRF Cookie
# 前端是 SPA，需要读取 csrftoken 并放到 X-CSRFToken 请求头
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_HTTPONLY = False
# 生产（DEBUG=False，经 Cloudflare / Caddy 提供 HTTPS）下强制 Cookie 只走加密连接，
# 防止会话在明文 HTTP 上被截获。本地 http 开发默认关闭，可用 DJANGO_SECURE_COOKIES 覆盖。
SECURE_COOKIES = env_bool("DJANGO_SECURE_COOKIES", not DEBUG)
SESSION_COOKIE_SECURE = SECURE_COOKIES
CSRF_COOKIE_SECURE = SECURE_COOKIES
# API 的 CSRF 失败返回 JSON，方便 SPA 展示错误
CSRF_FAILURE_VIEW = "core.views.csrf_failure"

# 反向代理（Nginx / 网关）后启用
# 注意：8000 端口必须只监听 127.0.0.1，否则外部可伪造 X-Forwarded-Proto
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
# 可信反代地址：只有来自这些地址的 CF-Connecting-IP / X-Forwarded-For 才会被采信。
# 反代不在宿主机回环上（如容器化 Caddy）时，把其地址加进来，例如
# TRUSTED_PROXY_IPS=127.0.0.1,::1,172.18.0.1
TRUSTED_PROXY_IPS = frozenset(env_list("TRUSTED_PROXY_IPS", "127.0.0.1,::1"))
# 这里不设 SECURE_SSL_REDIRECT / SECURE_HSTS_SECONDS：
# 跳转与 HSTS 由前置代理负责（Caddy 模板已带 HSTS；Cloudflare 用 Always Use HTTPS），
# 且容器 HEALTHCHECK 走 http://127.0.0.1:8000/api/core/health/，开重定向会让探测失败。
X_FRAME_OPTIONS = "DENY"

# ---------------------------------------------------------------------------
# 第三方登录（Apple / Google）
# ---------------------------------------------------------------------------
APPLE_CLIENT_ID = env("APPLE_CLIENT_ID")  # Service ID
# 目前 id_token 验证模式不需要 APPLE_TEAM_ID。
# 未来如需 server-side refresh token 流程，再启用下方配置：
# APPLE_TEAM_ID = env("APPLE_TEAM_ID", "")
# APPLE_KEY_ID = env("APPLE_KEY_ID", "")

GOOGLE_CLIENT_ID = env("GOOGLE_CLIENT_ID")  # OAuth 2.0 Web 客户端 ID

# ---------------------------------------------------------------------------
# 日志
# ---------------------------------------------------------------------------
LOG_LEVEL = env("DJANGO_LOG_LEVEL", "INFO").upper()

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "default": {
            "format": "[{asctime}] {levelname} {name}: {message}",
            "style": "{",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "default",
        },
    },
    "root": {"handlers": ["console"], "level": LOG_LEVEL},
    "loggers": {
        "django.request": {
            "handlers": ["console"],
            "level": "WARNING",
            "propagate": False,
        },
    },
}

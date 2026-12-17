"""Django 路由入口。

- `/admin/`      Django 管理后台
- `/api/core/`   核心接口（健康检查、系统信息）
- `/api/auth/`   账号与第三方登录接口
- `/api/preferences/` 用户外观与行情同步偏好
- `/api/channels/` 渠道管理
- `/api/market-data/` 共享资产、价格与汇率
- `/api/snapshots/` 每日快照与收益重算
- `/api/sips/` 定投计划与扣款排期
- `/api/transactions/` 交易流水、成交与导出
- `/api/quote-sync/` 行情同步与任务状态
- `/api/portfolio/` 持仓、估值与资产详情
- `/api/data-management/` 账本统计与清空
- `/api/analytics/` 收益分析
- `/api/schema/`、`/api/docs/`、`/api/redoc/`  接口文档（仅 API_DOCS_ENABLED 时注册）
- 其余路径       返回 Vue SPA 的入口（容器内前端产物已构建进 staticfiles）

各 app 的 URLconf 在这里平级挂载，避免出现 ``core:accounts:`` 这类嵌套命名空间。
"""

from django.conf import settings
from django.contrib import admin
from django.urls import URLPattern, URLResolver, include, path, re_path
from drf_spectacular.views import (
    SpectacularAPIView,
    SpectacularRedocView,
    SpectacularSwaggerView,
)

from core.views import SpaView

admin.site.site_header = "Fund Pooling 管理后台"
admin.site.site_title = "Fund Pooling"
admin.site.index_title = "系统管理"

# Django 约定：app_name / urlpatterns 必须小写
urlpatterns: list[URLPattern | URLResolver] = [
    path("admin/", admin.site.urls),
    path("api/core/", include("core.urls")),
    path("api/auth/", include("accounts.urls")),
    path("api/preferences/", include("preferences.urls")),
    path("api/channels/", include("channels.urls")),
    path("api/market-data/", include("market_data.urls")),
    path("api/snapshots/", include("snapshots.urls")),
    path("api/sips/", include("sips.urls")),
    path("api/transactions/", include("transactions.urls")),
    path("api/quote-sync/", include("quote_sync.urls")),
    path("api/portfolio/", include("portfolio.urls")),
    path("api/data-management/", include("data_management.urls")),
    path("api/analytics/", include("analytics.urls")),
]

# 接口文档只在显式开启时注册（默认跟随 DEBUG，生产 DJANGO_DEBUG=false 即关闭）。
# 未注册时 /api/docs/ 是真正的 404：路径本身不存在，不会泄露接口清单。
if settings.API_DOCS_ENABLED:
    urlpatterns += [
        path("api/schema/", SpectacularAPIView.as_view(), name="schema"),
        path("api/docs/", SpectacularSwaggerView.as_view(url_name="schema"), name="swagger-ui"),
        path("api/redoc/", SpectacularRedocView.as_view(url_name="schema"), name="redoc"),
    ]

# SPA 兜底：API / 后台 / 静态资源之外的路径都交给前端路由。必须始终放在最后。
urlpatterns += [re_path(r"^(?!api/|admin/|static/|media/)", SpaView.as_view(), name="spa")]

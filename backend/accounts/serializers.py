"""账号接口的请求与响应结构。

这些序列化器只用于生成 OpenAPI 文档，实际校验仍由视图内的逻辑完成；
字段说明以接口行为为准，避免文档与实现脱节。
"""

from typing import Any

from rest_framework import serializers


class UserSerializer(serializers.Serializer[Any]):
    """返回给前端的用户信息（不含敏感字段）。"""

    id = serializers.IntegerField()
    username = serializers.CharField()
    email = serializers.EmailField(allow_blank=True)
    is_staff = serializers.BooleanField()
    is_superuser = serializers.BooleanField()


class UserEnvelopeSerializer(serializers.Serializer[Any]):
    """登录 / 当前用户接口的响应体。"""

    user = UserSerializer()


class CsrfTokenSerializer(serializers.Serializer[Any]):
    """CSRF token 响应。"""

    # 对外字段名沿用 Django 习惯的 csrfToken，前端按这个键读取
    csrfToken = serializers.CharField(  # noqa: N815
        help_text="写入 csrftoken Cookie 的同一个值"
    )


class AuthConfigSerializer(serializers.Serializer[Any]):
    """前端运行时的第三方登录配置。"""

    google_client_id = serializers.CharField(allow_blank=True)
    apple_client_id = serializers.CharField(allow_blank=True)


class LoginSerializer(serializers.Serializer[Any]):
    """密码登录请求体。"""

    username = serializers.CharField(help_text="用户名或邮箱；也接受 identifier 别名")
    password = serializers.CharField(write_only=True)


class _FullNameSerializer(serializers.Serializer[Any]):
    """Apple 首次授权返回的姓名。"""

    given_name = serializers.CharField(required=False, allow_blank=True)
    family_name = serializers.CharField(required=False, allow_blank=True)


class AppleLoginSerializer(serializers.Serializer[Any]):
    """Apple 登录请求体。"""

    id_token = serializers.CharField(help_text="Apple Identity Token")
    full_name = _FullNameSerializer(required=False, allow_null=True)


class GoogleLoginSerializer(serializers.Serializer[Any]):
    """Google 登录请求体。"""

    credential = serializers.CharField(help_text="Google Identity Services 返回的 ID token")
    full_name = _FullNameSerializer(required=False, allow_null=True)


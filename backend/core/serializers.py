"""核心接口的响应结构。

这些序列化器只用于生成 OpenAPI 文档，返回体仍由视图直接构造。
"""

from typing import Any

from rest_framework import serializers


class ApiRootSerializer(serializers.Serializer[Any]):
    """API 索引响应。"""

    service = serializers.CharField()
    version = serializers.CharField()
    endpoints = serializers.DictField(child=serializers.CharField())


class DatabaseHealthSerializer(serializers.Serializer[Any]):
    """数据库探测结果。"""

    status = serializers.ChoiceField(choices=["ok", "error"])
    latency_ms = serializers.FloatField()
    error = serializers.CharField(allow_null=True, required=False)


class HealthSerializer(serializers.Serializer[Any]):
    """健康检查响应。"""

    status = serializers.ChoiceField(choices=["ok", "error"])
    service = serializers.CharField()
    version = serializers.CharField()
    debug = serializers.BooleanField()
    time = serializers.CharField(help_text="服务器本地时间（ISO 8601）")
    database = DatabaseHealthSerializer()


class SystemInfoSerializer(serializers.Serializer[Any]):
    """运行环境信息（仅管理员可见）。"""

    service = serializers.CharField()
    version = serializers.CharField()
    debug = serializers.BooleanField()
    python = serializers.CharField()
    django = serializers.CharField()
    platform = serializers.CharField()
    timezone = serializers.CharField()
    database_engine = serializers.CharField()
    database_host = serializers.CharField()
    database_name = serializers.CharField()


class ErrorSerializer(serializers.Serializer[Any]):
    """错误响应体。"""

    detail = serializers.CharField()
    code = serializers.CharField(
        required=False, help_text="session_user_changed 表示需要重新确认账号，不应自动重试。"
    )

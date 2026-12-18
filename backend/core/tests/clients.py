"""Test helpers for opening a page with its authenticated account."""

from django.contrib.auth.models import User
from django.test import Client
from rest_framework.test import APIClient

from core.permissions import USER_HEADER


def open_page(client: Client, user: User) -> None:
    """模拟登录后打开该账号的页面，单次请求仍可显式传入其他编号测试冲突。"""
    if isinstance(client, APIClient):
        client.force_authenticate(user)
    else:
        client.force_login(user)
    client.defaults["HTTP_" + USER_HEADER.upper().replace("-", "_")] = str(user.pk)

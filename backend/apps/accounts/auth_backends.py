"""自定义认证后端：支持用户名或邮箱登录。"""

from typing import Any

from django.contrib.auth.backends import ModelBackend
from django.contrib.auth.models import User
from django.http import HttpRequest


class EmailOrUsernameBackend(ModelBackend):
    """用户名精确匹配；否则按邮箱（不区分大小写）匹配。

    邮箱匹配到多个账号时拒绝登录，提示用户改用用户名。
    """

    def authenticate(
        self,
        request: HttpRequest | None,
        username: str | None = None,
        password: str | None = None,
        **kwargs: Any,
    ) -> User | None:
        """先按用户名精确匹配，再按邮箱（不区分大小写）匹配。"""
        # 本项目用 SQL 迁移直接约束 auth_user，等价于 AUTH_USER_MODEL=auth.User。
        # 直接引用具体模型还能让 Pyright 正确推断（它不执行 mypy 的 django-stubs 插件）。
        identifier = username or kwargs.get(User.USERNAME_FIELD)

        if not identifier or password is None:
            return None

        # 1) 用户名精确匹配（保持 Django 默认的大小写敏感行为）
        try:
            user = User.objects.get_by_natural_key(identifier)
        except User.DoesNotExist:
            user = None

        if user is not None:
            if user.check_password(password) and self.user_can_authenticate(user):
                return user
            return None

        # 2) 邮箱匹配（不区分大小写）
        matches = list(User.objects.filter(email__iexact=identifier))
        if len(matches) == 1:
            user = matches[0]
            if user.check_password(password) and self.user_can_authenticate(user):
                return user
            return None

        # 账号不存在（或邮箱有歧义）：仍然跑一次哈希运算，抹平与「账号存在但密码错误」
        # 之间的响应时间差，避免攻击者用耗时差异枚举已注册的用户名 / 邮箱。
        # 与 Django 内建 ModelBackend 的做法一致（见 ticket #20760）。
        User().set_password(password)
        return None

from django.contrib.auth.models import User


def lock_user(user_id: int) -> User:
    """在事务内先锁定用户，串行化渠道与账本写入。"""
    return User.objects.select_for_update().get(pk=user_id)

"""日结和清空账本共用的事务锁顺序。"""

from django.contrib.auth.models import User

from accounts.locks import lock_user
from market_data.services.quotes import lock_market_data


def lock_snapshot_book(user: User) -> None:
    """Serialize settlement and clearing against quote repairs, then against book writes."""
    lock_market_data(writing=False)
    lock_user(user.pk)

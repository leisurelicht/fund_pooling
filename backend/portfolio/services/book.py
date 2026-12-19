"""让总览、资产详情和列表的交易重放与持仓估值使用同一时点。"""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from django.contrib.auth.models import User
from django.utils import timezone

from analytics.returns import annualized_return
from market_data.calendar import SHANGHAI
from market_data.models import Asset
from portfolio.domain.position import Grouping, PositionRow, PositionTotals, value_ledger
from transactions.domain.ledger import Ledger, load_ledger


@dataclass(frozen=True)
class ValuedBook:
    """按同一用户、日期和资产范围载入的账本及估值。"""

    ledger: Ledger
    rows: list[PositionRow]
    totals: PositionTotals

    @property
    def annualized_return(self) -> Decimal | None:
        """分渠道金额已按资产和场所合并取整，在途按实付金额计入期末价值。"""
        if self.totals.missing_price or self.totals.missing_fx:
            return None
        return annualized_return(
            self.ledger.investor_flows,
            self.ledger.day,
            self.totals.market_value + self.ledger.in_transit,
        )


def value_book(
    user: User,
    as_of: datetime,
    *,
    asset: Asset | None = None,
    group: Grouping = "asset",
    include_zero: bool = False,
) -> ValuedBook:
    """只重放一次账本，同一天的界面请求和日结均按上海日期取数。"""
    day = timezone.localdate(as_of, timezone=SHANGHAI)
    ledger = load_ledger(user, day, asset=asset, share_relations=True)
    rows, totals = value_ledger(ledger, group=group, include_zero=include_zero, as_of=as_of)
    return ValuedBook(ledger, rows, totals)

"""根据账本需要同步美元兑人民币参考汇率。"""

from datetime import date, datetime

from django.contrib.auth.models import User
from django.db import DatabaseError

from market_data.calendar import ONE_DAY, SHANGHAI, ecb_reference_day
from market_data.models import Asset, FxRate
from market_data.providers import sources
from market_data.services.quotes import store_quotes
from portfolio.domain.exposure import HoldingIntervals
from quote_sync.results import Batch, failure
from sips.queries import usd_rate_dates
from snapshots.quote_gaps import SnapshotRange, pending_fx_dates


def fx_days(
    user: User,
    held: HoldingIntervals,
    as_of: datetime,
    *,
    manual: bool,
    period: SnapshotRange | None = None,
) -> set[date]:
    """合并美元持仓、定投备汇和待修复快照的需求，手动同步还请求最新汇率。"""
    latest = sources.latest_ecb_day(as_of)
    today = as_of.astimezone(SHANGHAI).date()
    required = pending_fx_dates(user, today, "USD", "CNY", period)
    if period is None:
        required.update(usd_rate_dates(user, today))
    days = {min(ecb_reference_day(day), latest) for day in required}
    if manual and period is None:
        days.add(latest)
    for pk in Asset.objects.filter(pk__in=held, currency="USD").values_list("pk", flat=True):
        for start, end in held[pk]:
            first = ecb_reference_day(start)
            day = min(ecb_reference_day(end), latest)
            while day >= first:
                days.add(day)
                day = ecb_reference_day(day - ONE_DAY)
    if days:
        days.difference_update(
            FxRate.objects.filter(
                base="USD", quote="CNY", date__range=(min(days), max(days))
            ).values_list("date", flat=True)
        )
    return days


def sync_fx(days: set[date]) -> Batch:
    """一次获取所有缺少的汇率，保留手工汇率的优先级。"""
    batch = Batch()
    if not days:
        return batch
    batch.request("USD/CNY", "fx", days)
    try:
        marks = sources.usd_cny_rates(days)
        written = store_quotes(
            # These dates were missing before the download. A concurrent fill
            # may already have settled snapshots at its rate.
            revise_rates=False,
            rates=[
                FxRate(base="USD", quote="CNY", date=day, rate=rate, provider=sources.FX_PROVIDER)
                for day, rate in marks.items()
            ],
        )
        missing = [
            failure("USD/CNY", "fx", day, "欧洲央行缺少同日双边报价")
            for day in sorted(days - marks.keys())
        ]
        batch.finish("USD/CNY", written, missing)
    except (sources.QuoteSourceError, DatabaseError) as exc:
        reason = str(exc) if isinstance(exc, sources.QuoteSourceError) else "汇率存储失败"
        batch.finish("USD/CNY", 0, [failure("USD/CNY", "fx", d, reason) for d in sorted(days)])
    return batch

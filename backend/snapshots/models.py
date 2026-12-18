"""每日快照和按用途记录的行情依赖。"""

import datetime as dt

from django.conf import settings
from django.contrib.postgres.fields import ArrayField
from django.db import models

from market_data.models import Asset, AssetPrice


class SnapshotRebuild(models.Model):
    """One replay per book, followed by a coalesced request for missing quotes."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        primary_key=True,
        related_name="snapshot_rebuild",
    )
    from_date = models.DateField(null=True)
    # Independent, ordered settlement dates. A correction must not create or
    # rewrite the intervening history like a ledger edit would.
    reprice_dates = ArrayField(models.DateField(), default=list, blank=True)
    quote_from = models.DateField(null=True)
    quote_to = models.DateField(null=True)
    quote_request = models.UUIDField(null=True, editable=False)
    error = models.CharField(max_length=160, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        """Keep a calendar cursor, a set of revised closes or a valid download request."""

        constraints = [
            models.CheckConstraint(
                condition=(
                    (models.Q(from_date__isnull=False) | ~models.Q(reprice_dates=[]))
                    & models.Q(
                        quote_from__isnull=True,
                        quote_to__isnull=True,
                        quote_request__isnull=True,
                    )
                    | models.Q(
                        quote_from__isnull=False,
                        quote_to__isnull=False,
                        quote_request__isnull=False,
                        quote_from__lte=models.F("quote_to"),
                    )
                ),
                name="snapshot_rebuild_has_work",
            )
        ]

    def __str__(self) -> str:
        return f"{self.user_id} / {self.first_day or self.quote_from}"

    @property
    def first_day(self) -> dt.date | None:
        """Earliest unprocessed close, including revisions preceding a ledger edit."""
        if not self.reprice_dates:
            return self.from_date
        first = self.reprice_dates[0]
        return min(first, self.from_date) if self.from_date else first


class DailySnapshot(models.Model):
    """用户每日资产定格，全 CNY 口径。

    每日一行。日终前的试算仍需在结算时间按最新流水定稿。
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="snapshots"
    )
    date = models.DateField()
    pending_close = models.BooleanField(default=False, editable=False, verbose_name="等待日终结算")
    baseline_only = models.BooleanField(default=False, editable=False, verbose_name="仅作期初基准")

    total_market_value = models.DecimalField(max_digits=20, decimal_places=2)
    remaining_cost = models.DecimalField(max_digits=20, decimal_places=2)
    holding_gain = models.DecimalField(max_digits=20, decimal_places=2)
    realized_gain = models.DecimalField(max_digits=20, decimal_places=2)

    in_transit = models.DecimalField(max_digits=14, decimal_places=2)
    net_inflow = models.DecimalField(max_digits=14, decimal_places=2)
    daily_gain = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)

    # A 14-digit cent amount over a one-cent base needs 16 integer percent digits.
    daily_gain_pct = models.DecimalField(max_digits=20, decimal_places=4, null=True, blank=True)

    missing_price = models.PositiveIntegerField(default=0)
    missing_fx = models.PositiveIntegerField(default=0)

    daily_gain_reason = models.CharField(max_length=64, blank=True)

    # Freeze quote gaps and dated cash adjustments at every settlement.
    valuation_inputs = models.JSONField(default=list, blank=True, editable=False)
    return_inputs = models.JSONField(default=dict, blank=True, editable=False)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        """每个用户每天只能有一条快照。"""

        verbose_name = "每日快照"
        verbose_name_plural = verbose_name
        ordering = ["-date"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "date"],
                name="unique_snapshot_per_user_date",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.user.username} {self.date}"


class SnapshotQuoteUse(models.Model):
    """需随行情重算的持仓或初始份额，包含披露期未结束且另有缺口的估值。"""

    snapshot = models.ForeignKey(DailySnapshot, on_delete=models.CASCADE, related_name="quote_uses")
    asset = models.ForeignKey(Asset, on_delete=models.PROTECT)
    kind = models.CharField(max_length=8, choices=AssetPrice.Kind.choices)
    currency = models.CharField(max_length=3)
    date = models.DateField(verbose_name="估值日")

    class Meta:
        """Use the same price for all channels of an asset traded at the same venue."""

        constraints = [
            models.UniqueConstraint(
                fields=["snapshot", "date", "asset", "kind"], name="unique_snapshot_quote_use"
            )
        ]
        indexes = [
            models.Index(fields=["asset", "kind", "date"], name="snapshot_price_use_idx"),
            models.Index(fields=["currency", "date"], name="snapshot_fx_use_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.snapshot_id} / {self.asset_id} {self.kind} {self.date}"


class DependencyScope(models.TextChoices):
    """行情影响本快照估值，或只影响前序基准引起的收益缺口。"""

    VALUATION = "valuation", "当日估值"
    BASELINE = "baseline", "前序估值"


class SnapshotPriceDependency(models.Model):
    """结算时未取得的应有价格，即使当时能沿用旧价也保留。"""

    snapshot = models.ForeignKey(
        DailySnapshot, on_delete=models.CASCADE, related_name="price_dependencies"
    )
    asset = models.ForeignKey(Asset, on_delete=models.PROTECT)
    kind = models.CharField(max_length=8, choices=AssetPrice.Kind.choices)
    date = models.DateField(verbose_name="价格所属日")
    scope = models.CharField(max_length=9, choices=DependencyScope.choices)

    class Meta:
        """按回补行情索引，与同一快照的用途一起去重。"""

        constraints = [
            models.UniqueConstraint(
                fields=["asset", "kind", "date", "snapshot", "scope"],
                name="unique_snapshot_price_dependency",
            )
        ]

    def __str__(self) -> str:
        return f"{self.snapshot_id} {self.asset_id} {self.kind} {self.date} {self.scope}"


class SnapshotFxDependency(models.Model):
    """结算时未取得的估值汇率。"""

    snapshot = models.ForeignKey(
        DailySnapshot, on_delete=models.CASCADE, related_name="fx_dependencies"
    )
    base = models.CharField(max_length=3)
    quote = models.CharField(max_length=3)
    date = models.DateField(verbose_name="汇率日期")
    scope = models.CharField(max_length=9, choices=DependencyScope.choices)

    class Meta:
        """同一快照下以币种对、估值日和用途去重。"""

        constraints = [
            models.UniqueConstraint(
                fields=["base", "quote", "date", "snapshot", "scope"],
                name="unique_snapshot_fx_dependency",
            )
        ]

    def __str__(self) -> str:
        return f"{self.snapshot_id} {self.base}/{self.quote} {self.date} {self.scope}"

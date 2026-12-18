"""定投计划：扣款周期、非交易日策略与起止条件。"""

from typing import Any
from uuid import uuid4

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from django.utils import timezone

from market_data.models import Asset


class SIPPlan(models.Model):
    """定投计划：意向（不是事实），扣款日自动生成待确认交易。"""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="sip_plans"
    )
    asset = models.ForeignKey(Asset, on_delete=models.PROTECT, related_name="sip_plans")
    channel = models.ForeignKey(
        "channels.UserChannel", on_delete=models.PROTECT, related_name="sip_plans"
    )

    amount = models.DecimalField(max_digits=14, decimal_places=2)

    class Frequency(models.TextChoices):
        """扣款周期。"""

        DAILY = "daily", "每日"
        WEEKLY = "weekly", "每周"
        BIWEEKLY = "biweekly", "双周"
        MONTHLY = "monthly", "每月"

    frequency = models.CharField(max_length=16, choices=Frequency.choices)

    deduction_day = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text="月扣 1–28，周扣 1–7（ISO）；每日定投为空",
    )

    class OnNonTrading(models.TextChoices):
        """非交易日的处理策略。每日定投不使用此策略。"""

        POSTPONE = "postpone", "顺延"
        SKIP = "skip", "跳过"

    on_non_trading = models.CharField(
        max_length=12,
        choices=OnNonTrading.choices,
        default=OnNonTrading.POSTPONE,
    )

    last_resumed_on = models.DateField(null=True, blank=True)
    schedule_known_since = models.DateTimeField(
        null=True, editable=False, help_text="可用当前排期解释历史的最早已知版本时间"
    )
    start_date = models.DateField()

    class EndType(models.TextChoices):
        """结束条件。"""

        UNLIMITED = "unlimited", "不限"
        BY_COUNT = "by_count", "按期数"
        BY_DATE = "by_date", "按截止日"

    end_type = models.CharField(max_length=12, choices=EndType.choices, default=EndType.UNLIMITED)
    end_count = models.PositiveIntegerField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)

    class Status(models.TextChoices):
        """计划状态。"""

        ACTIVE = "active", "进行中"
        PAUSED = "paused", "已暂停"
        ENDED = "ended", "已结束"

    status = models.CharField(max_length=12, choices=Status.choices, default=Status.ACTIVE)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        """按用户和状态索引。"""

        verbose_name = "定投计划"
        verbose_name_plural = verbose_name
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=~Q(frequency="daily")
                | Q(deduction_day__isnull=True, on_non_trading="postpone"),
                name="daily_sip_schedule_fields",
            ),
        ]
        indexes = [
            models.Index(fields=["user", "status"]),
        ]

    def __str__(self) -> str:
        return f"{self.user.username} {self.asset.code} {self.frequency}"

    def save(self, **kwargs: Any) -> None:
        """Daily plans run on open days; normalize unused scheduling inputs on write."""
        fields = kwargs.get("update_fields")
        schedule_fields = {"frequency", "deduction_day", "on_non_trading"}
        if self.frequency == self.Frequency.DAILY and (
            fields is None or schedule_fields.intersection(fields)
        ):
            self.on_non_trading = self.OnNonTrading.POSTPONE
            self.deduction_day = None
            if fields is not None:
                kwargs["update_fields"] = set(fields) | {"deduction_day", "on_non_trading"}
        super().save(**kwargs)

    def clean(self) -> None:
        """后台新建计划也要选本账本的可用渠道，归档不影响既有计划。"""
        super().clean()
        if not self.channel_id or not self.user_id:
            return
        if self.channel.user_id != self.user_id:
            raise ValidationError({"channel": "请选择该用户自己的渠道"})
        if self._state.adding and self.channel.is_archived:
            raise ValidationError({"channel": "新建定投请选择未归档的渠道"})


class SIPCreateRequest(models.Model):
    """保存一次新建意图。登记键用于找回请求，确认和放弃只认服务端签发的编号。"""

    class Status(models.TextChoices):
        """完成和放弃不可逆，未处理请求按截止时间自动过期。"""

        PENDING = "pending", "待确认"
        COMPLETED = "completed", "已创建"
        CANCELLED = "cancelled", "已放弃"
        EXPIRED = "expired", "已过期"

    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="sip_create_requests"
    )
    key = models.UUIDField()
    # 保留原提交内容和展示信息。未确认的请求不占用渠道，确认时重新检查归属和可用性。
    terms = models.JSONField()
    original_asset_id = models.PositiveBigIntegerField()
    asset_name = models.CharField(max_length=128)
    currency = models.CharField(max_length=3, choices=Asset.Currency.choices)
    channel_name = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    cancelled_at = models.DateTimeField(null=True)
    plan = models.OneToOneField(
        SIPPlan, on_delete=models.CASCADE, null=True, related_name="create_request"
    )

    class Meta:
        """同一账本内一个登记键只有一份回执，放弃和完成互斥。"""

        constraints = [
            models.UniqueConstraint(fields=["user", "key"], name="unique_sip_intent_per_user"),
            models.CheckConstraint(
                condition=Q(plan__isnull=True) | Q(cancelled_at__isnull=True),
                name="sip_request_single_outcome",
            ),
        ]
        indexes = [
            models.Index(
                fields=["user", "expires_at"],
                condition=Q(plan__isnull=True, cancelled_at__isnull=True),
                name="sip_pending_requests",
            )
        ]

    def __str__(self) -> str:
        return f"{self.user_id} {self.pk} {self.status.label}"

    @property
    def status(self) -> Status:
        """已完成的请求始终指向原计划，无需定时任务更新过期标记。"""
        if self.plan_id is not None:
            return self.Status.COMPLETED
        if self.cancelled_at is not None:
            return self.Status.CANCELLED
        if self.expires_at <= timezone.now():
            return self.Status.EXPIRED
        return self.Status.PENDING


class SIPScheduleWindow(models.Model):
    """曾可执行的排期版本。数据库在条件实际改变时保存，用于解释历史期次。"""

    plan = models.ForeignKey(SIPPlan, on_delete=models.CASCADE, related_name="past_schedules")
    schedule_known_since = models.DateTimeField(null=True)
    ended_at = models.DateTimeField()
    continues_cycle = models.BooleanField(help_text="仅调整结束条件，原周期及申购资格连续")
    market = models.CharField(max_length=2)
    start_date = models.DateField()
    last_resumed_on = models.DateField(null=True)
    frequency = models.CharField(max_length=16)
    deduction_day = models.PositiveSmallIntegerField(null=True)
    on_non_trading = models.CharField(max_length=12)
    end_type = models.CharField(max_length=12)
    end_count = models.PositiveIntegerField(null=True)
    end_date = models.DateField(null=True)

    class Meta:
        """倒序搜索最近一个有休市未执行期次的版本。"""

        ordering = ["-ended_at", "-pk"]

    def __str__(self) -> str:
        return f"{self.plan_id} {self.ended_at}"


class SIPMissingRate(models.Model):
    """本期开市但调度找不到实扣汇率。保留当时的原期及执行日供历史查询。"""

    plan = models.ForeignKey(SIPPlan, on_delete=models.CASCADE, related_name="fx_skips")
    scheduled = models.DateField()
    execution = models.DateField()
    # 缺汇后计划可能改额，补执行时仍使用原期金额。
    amount = models.DecimalField(max_digits=14, decimal_places=2, editable=False)

    class Meta:
        """按最近原期查询，重复运行只记录一次。"""

        ordering = ["-scheduled", "-execution"]
        constraints = [
            models.UniqueConstraint(
                fields=["plan", "scheduled", "execution"], name="unique_sip_fx_skip"
            )
        ]

    def __str__(self) -> str:
        return f"{self.plan_id} {self.scheduled} → {self.execution}"


class SIPSlotOccupancy(models.Model):
    """A current deduction or the destination of a slot transfer after a correction."""

    plan = models.ForeignKey(SIPPlan, on_delete=models.CASCADE, related_name="slots")
    transaction = models.OneToOneField(
        "transactions.Transaction",
        null=True,
        on_delete=models.CASCADE,
        related_name="installment_slot",
    )
    slot = models.UUIDField(primary_key=True, editable=False)
    successor = models.UUIDField(null=True, editable=False, db_index=True)

    class Meta:
        """A transferred slot points to another slot and cannot itself hold a debit."""

        constraints = [
            models.CheckConstraint(
                condition=Q(transaction__isnull=False, successor__isnull=True)
                | (
                    Q(transaction__isnull=True, successor__isnull=False)
                    & ~Q(successor=models.F("slot"))
                ),
                name="sip_slot_has_debit_or_distinct_successor",
            )
        ]

    def __str__(self) -> str:
        return f"{self.transaction_id} {self.slot}"


class SIPReconciliation(models.Model):
    """The user's platform-statement decision for one void operation and its replacement."""

    class Decision(models.TextChoices):
        """Which platform deductions occurred."""

        ORIGINAL = "original", "仅原笔扣款"
        REPLACEMENT = "replacement", "仅补位扣款"
        BOTH = "both", "两笔均扣款"

    change = models.OneToOneField(
        "transactions.TransactionStatusChange",
        on_delete=models.CASCADE,
        related_name="reconciliation",
    )
    reviewed_replacement = models.ForeignKey(
        "transactions.Transaction",
        on_delete=models.RESTRICT,
        related_name="statement_reviews",
    )
    original_slot = models.UUIDField(null=True, editable=False, db_index=True)
    replacement_slot = models.UUIDField(null=True, editable=False, db_index=True)
    decision = models.CharField(max_length=12, choices=Decision.choices)
    client_request_id = models.UUIDField()
    occurred_at = models.DateTimeField(auto_now_add=True)

    # Preserve the reviewed versions and posted row for an exact retry after later activity.
    request_fingerprint = models.CharField(max_length=64, blank=True, default="")
    result = models.JSONField(default=dict, editable=False)

    def __str__(self) -> str:
        return f"{self.change_id} {self.decision}"

    def save_receipt(self, receipt: dict[str, Any]) -> None:
        """Freeze the reviewed response before the ledger transaction commits."""
        self.result = receipt
        self.save(update_fields=["result"])

"""Shared safeguards for derived records and concurrent admin edits."""

from datetime import datetime
from typing import Any

from django import forms
from django.contrib import admin
from django.db import models
from django.http import HttpRequest, HttpResponse
from django.utils import timezone

from core.errors import BusinessError, ConflictError, InvalidInputError


class ReadOnlyAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    """Allow inspection of records maintained by a service, including their history."""

    def has_add_permission(self, request: HttpRequest) -> bool:
        """Only the service may create records."""
        return False

    def has_change_permission(self, request: HttpRequest, obj: models.Model | None = None) -> bool:
        """Disallow direct changes, including a POST from an old tab."""
        return False

    def has_delete_permission(self, request: HttpRequest, obj: models.Model | None = None) -> bool:
        """Disable both single and bulk deletion."""
        return False


STALE_EDIT = "记录已更新，请刷新页面并核对最新内容后再提交。"


class VersionedForm(forms.ModelForm):  # type: ignore[type-arg]
    """Carry the exact version seen when the operator opened the form."""

    reviewed_version = forms.CharField(widget=forms.HiddenInput, required=False)

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Preserve microseconds rather than formatting the timestamp as a date widget."""
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.initial["reviewed_version"] = self.instance.updated_at.isoformat()

    def clean(self) -> dict[str, Any]:
        """Reject a stale or missing version before applying submitted fields to the instance."""
        super().clean()
        data = self.cleaned_data
        if self.instance.pk and data.get("reviewed_version") != self.initial["reviewed_version"]:
            raise forms.ValidationError(STALE_EDIT)
        return data


class VersionedAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    """Check the page version on POST and recheck the loaded instance under the write lock."""

    form = VersionedForm

    @staticmethod
    def check_revision(current: datetime, reviewed: datetime) -> None:
        """Detect a commit between form validation and acquisition of the lock."""
        if current != reviewed:
            raise ConflictError(STALE_EDIT)

    def save_model(self, request: HttpRequest, obj: Any, form: Any, change: bool) -> None:
        """Compare and update simple records in one statement, without rewriting foreign keys."""
        if not change:
            super().save_model(request, obj, form, change)
            return
        fields = {name: getattr(obj, name) for name in form.changed_data}
        current = self.get_queryset(request).filter(pk=obj.pk, updated_at=obj.updated_at)
        obj.updated_at = timezone.now()
        if not current.update(**fields, updated_at=obj.updated_at):
            raise ConflictError(STALE_EDIT)

    def changeform_view(
        self,
        request: HttpRequest,
        object_id: str | None = None,
        form_url: str = "",
        extra_context: dict[str, Any] | None = None,
    ) -> HttpResponse:
        """Report a rejected edit only after Django rolls back the entire admin transaction."""
        try:
            return super().changeform_view(request, object_id, form_url, extra_context)
        except BusinessError as exc:
            detail = exc.detail
            message = detail if isinstance(detail, str) else " ".join(detail.values())
            return HttpResponse(
                message,
                status=400 if isinstance(exc, InvalidInputError) else 409,
                content_type="text/plain; charset=utf-8",
            )

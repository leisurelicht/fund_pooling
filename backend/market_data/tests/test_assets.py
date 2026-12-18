"""Global asset catalog, versioned rules and asset administration."""

from datetime import date, time

from django.contrib.auth.models import User
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse

from core.tests.clients import open_page
from market_data.models import Asset, AssetRule


class AssetCatalogTests(TestCase):
    """Product codes are unique and searchable across all users."""

    def setUp(self) -> None:
        """Start with an authenticated user and a shared instrument."""
        open_page(self.client, User.objects.create_user("editor", email="editor@example.test"))
        Asset.objects.create(code="LOF", name="LOF", type="index", is_listed=True)

    def test_asset_creation_requires_a_json_object(self) -> None:
        """Bad payloads reach DRF validation before any lookup on the submitted code."""
        url = reverse("market_data:asset-list")
        for payload in ([], [1], "text", 1):
            with self.subTest(payload=payload):
                response = self.client.post(url, payload, content_type="application/json")
                self.assertEqual(response.status_code, 400)
        self.assertEqual(Asset.objects.count(), 1)

    def test_exact_asset_code_precedes_paginated_fuzzy_results(self) -> None:
        """An existing exact match stays selectable even when twenty earlier codes contain it."""
        url = reverse("market_data:asset-list")
        codes = [f"{index:03}XYZ" for index in range(20)]
        Asset.objects.bulk_create([Asset(code=code, type="index", name=code) for code in codes])
        asset = {"code": "XYZ", "type": "bond", "name": "平台资产"}
        self.assertEqual(
            self.client.post(url, asset, content_type="application/json").status_code, 201
        )
        self.assertEqual(
            self.client.post(url, asset, content_type="application/json").status_code, 409
        )
        first = self.client.get(url, {"q": "XYZ"}).json()
        second = self.client.get(url, {"q": "XYZ", "page": "2"}).json()
        self.assertEqual(first["count"], 21)
        self.assertEqual(
            [row["code"] for row in first["results"] + second["results"]], ["XYZ", *codes]
        )
        self.assertEqual(self.client.get(url, {"q": "LOF"}).json()["results"][0]["code"], "LOF")


class AssetRuleTests(TestCase):
    """Maintain versioned product terms independently of investment records."""

    def test_select_rules_by_effective_date(self) -> None:
        """产品类型与市场提供默认值，后发布的完整版本不会改变此前规则。"""
        fund = Asset.objects.create(code="QD", name="规则测试", type="qdii", market="US")
        first, second = date(2026, 1, 2), date(2026, 2, 1)
        AssetRule.objects.create(
            asset=fund,
            effective_from=first,
            announcement="公告一",
            cutoff_time=time(14, 30),
            confirmation_days=3,
            open_calendar="CN_US",
            nav_calendar="US",
            nav_lag_days=2,
            close_calendar="CN",
            close_lag_days=0,
        )
        AssetRule.objects.create(
            asset=fund, effective_from=second, announcement="公告二", confirmation_days=0
        )
        before = fund.rules_on(date(2026, 1, 1))
        self.assertEqual((before.confirmation_days, before.open_calendar), (2, "US"))
        self.assertIsNone(before.nav_lag_days)
        prior = fund.rules_on(first)
        self.assertEqual(
            (
                prior.cutoff_time,
                prior.confirmation_days,
                prior.open_calendar,
                prior.nav_calendar,
                prior.nav_lag_days,
                prior.close_calendar,
                prior.close_lag_days,
            ),
            (time(14, 30), 3, "CN_US", "US", 2, "CN", 0),
        )
        self.assertEqual(fund.rules_on(second).confirmation_days, 0)
        with self.assertRaises(IntegrityError), transaction.atomic():
            AssetRule.objects.create(asset=fund, effective_from=first, announcement="重复日期")
        with self.assertRaises(IntegrityError), transaction.atomic():
            AssetRule.objects.create(asset=fund, effective_from=date(2026, 3, 1), announcement="")
        domestic = Asset.objects.create(code="CN", type="index", market="CN")
        self.assertEqual(domestic.rules_on(first).confirmation_days, 1)

    def test_maintain_versions_in_asset_admin(self) -> None:
        """通过日常资产维护页面追加公告，旧版在提交时保持只读。"""
        admin = User.objects.create_superuser("rule-admin", email="rule-admin@example.test")
        self.client.force_login(admin)
        asset = Asset.objects.create(code="ADM", name="测试", type="index")
        url = reverse("admin:market_data_asset_change", args=[asset.pk])
        fields = {
            "reviewed_version": asset.updated_at.isoformat(),
            "code": asset.code,
            "name": asset.name,
            "type": asset.type,
            "market": asset.market,
            "currency": asset.currency,
            "status": asset.status,
            "rules-TOTAL_FORMS": "1",
            "rules-INITIAL_FORMS": "0",
            "rules-0-effective_from": "2026-01-01",
            "rules-0-announcement": "公告一",
            "rules-0-confirmation_days": "2",
        }
        self.assertEqual(self.client.post(url, fields).status_code, 302)
        original = asset.rules.get()
        asset.refresh_from_db()
        fields.update(
            {
                "reviewed_version": asset.updated_at.isoformat(),
                "rules-TOTAL_FORMS": "2",
                "rules-INITIAL_FORMS": "1",
                "rules-0-id": str(original.pk),
                "rules-0-confirmation_days": "6",
                "rules-1-effective_from": "2026-02-01",
                "rules-1-announcement": "公告二",
                "rules-1-confirmation_days": "3",
            }
        )
        self.assertEqual(self.client.post(url, fields).status_code, 302)
        self.assertEqual(asset.rules_on(date(2026, 1, 7)).confirmation_days, 2)
        self.assertEqual(asset.rules_on(date(2026, 2, 7)).confirmation_days, 3)

"""Keep the ledger replay usable by jobs and valuation without loading HTTP endpoints."""

import ast
from collections.abc import Iterator
from importlib.util import resolve_name
from pathlib import Path

from django.test import SimpleTestCase

BACKEND = Path(__file__).resolve().parents[2]


def imported_modules(path: Path) -> Iterator[str]:
    """Include both absolute and package-relative imports, even inside functions."""
    package = ".".join(path.parent.relative_to(BACKEND).parts)
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            yield from (f"{alias.name}." for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            source = resolve_name("." * node.level + (node.module or ""), package)
            yield from (f"{source}.{alias.name}." for alias in node.names)


class LedgerBoundaryTests(SimpleTestCase):
    """Enforce the dependency directions used by manual entry, SIP scheduling and settlement."""

    def test_ledger_layers(self) -> None:
        """Only routes wire views together. Jobs and business logic must run without DRF."""
        for app in ("transactions", "sips"):
            for path in (BACKEND / app).rglob("*.py"):
                layer = path.relative_to(BACKEND / app).parts[0].removesuffix(".py")
                if layer in {"tests", "migrations", "urls"}:
                    continue
                for module in imported_modules(path):
                    with self.subTest(file=path.relative_to(BACKEND), dependency=module):
                        self.assertFalse(module.startswith(("transactions.views.", "sips.views.")))
                        if app == "sips" and module.startswith("transactions."):
                            self.assertIn(module.split(".")[1], {"domain", "models"})
                        if app == "transactions" and module.startswith("snapshots."):
                            self.assertEqual(path.name, "receipts.py")
                            self.assertIn(module.split(".")[1], {"ranges", "serializers"})
                        if layer in {"domain", "queries", "services", "management"}:
                            self.assertFalse(module.startswith(("portfolio.", "snapshots.")))
                            self.assertFalse(
                                module.startswith(
                                    (
                                        "rest_framework.",
                                        "drf_spectacular.",
                                        "django.http.",
                                        "django.shortcuts.",
                                        "core.api.",
                                        "core.fields.",
                                    )
                                )
                            )
                            self.assertNotIn(".serializers.", module)
                        if layer == "domain":
                            self.assertNotIn(".services.", module)
                            self.assertNotIn(".queries.", module)
                        if app == "transactions" and layer == "domain":
                            self.assertNotIn(
                                module.split(".")[0],
                                {"sips", "portfolio", "snapshots", "analytics", "quote_sync"},
                            )

    def test_valuation_and_settlement_read_the_book(self) -> None:
        """Portfolio and snapshots can replay facts without invoking mutation services."""
        for folder in ("portfolio/domain", "portfolio/services", "snapshots"):
            for path in (BACKEND / folder).rglob("*.py"):
                if {"migrations", "tests"}.intersection(path.parts):
                    continue
                for module in imported_modules(path):
                    if module.startswith("transactions."):
                        with self.subTest(file=path.relative_to(BACKEND), dependency=module):
                            self.assertIn(module.split(".")[1], {"domain", "models", "queries"})

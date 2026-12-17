"""价格和汇率共用的同步计数及失败记录。"""

from dataclasses import dataclass, field
from datetime import date
from typing import TypedDict


class Failure(TypedDict):
    """The exact missing price or currency pair, suitable for the settings failure list."""

    code: str
    kind: str
    date: str
    reason: str


class SyncCounts(TypedDict):
    """按资产或币种对分别统计同步结果。"""

    success: int
    failed: int


class PriceSyncResult(SyncCounts):
    """按基金计数，附每条未补齐的价格。"""

    failures: list[Failure]


class QuoteSyncResult(TypedDict):
    """一次同步的回执，完整的失败明细保存在当前账本的状态中。"""

    price: PriceSyncResult
    fx: SyncCounts
    as_of: str


@dataclass
class Batch:
    """Count a fund/pair once; a partial history can have writes and outstanding failures."""

    updated: set[str] = field(default_factory=set)
    failures: list[Failure] = field(default_factory=list)
    requested: set[tuple[str, str, str]] = field(default_factory=set)

    def request(self, code: str, kind: str, days: set[date]) -> None:
        """Track exactly which previous errors a targeted retry may replace."""
        self.requested.update((code, kind, d.isoformat()) for d in days)

    def finish(self, code: str, changed: int, failures: list[Failure]) -> None:
        """A no-op advances neither the counts nor the source's last-success timestamp."""
        if changed:
            self.updated.add(code)
        self.failures.extend(failures)

    def counts(self) -> SyncCounts:
        """Count distinct assets/pairs after all obsolete failure dates have been removed."""
        failed = {f["code"] for f in self.failures}
        return {"success": len(self.updated - failed), "failed": len(failed)}


def failure(code: str, kind: str, day: date, reason: str) -> Failure:
    """按行情所属日期记录缺失内容，供任务状态与设置页共用。"""
    return Failure(code=code, kind=kind, date=day.isoformat(), reason=reason)

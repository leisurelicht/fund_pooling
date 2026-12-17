"""Durable per-account calendar replay for ledger changes and missing closes."""

import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from functools import partial
from uuid import uuid4

from django.conf import settings
from django.contrib.auth.models import User
from django.db import DatabaseError, connections, transaction

from accounts.locks import locked_book
from market_data.calendar import ONE_DAY
from quote_sync.services import needs_snapshot_sync, sync_snapshot_quotes
from snapshots import ranges
from snapshots.locks import quote_worker_lock
from snapshots.models import SnapshotRebuild
from snapshots.settlement import RecalculateResult, range_transaction, recalculate_days

logger = logging.getLogger(__name__)
# A short batch releases the quote and owner locks between chunks of a long history.
BATCH_SIZE = 30
_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="snapshot-rebuild")


def _background(user_id: int) -> None:
    try:
        run_rebuild(user_id)
    except DatabaseError:
        # If the database itself was unavailable, the durable request is still pending.
        logger.exception("Snapshot worker lost database access for book %s", user_id)
    finally:
        connections.close_all()


def _dispatch(user_id: int) -> None:
    # The periodic command also drains committed requests after a restart or failed dispatch.
    if settings.SNAPSHOT_REBUILD_ON_COMMIT:
        transaction.on_commit(partial(_executor.submit, _background, user_id), robust=True)


def queue_rebuild(
    *, user_id: int, since: date, detected_gap: bool = False, **_kwargs: object
) -> bool:
    """Merge under the owner lock. Only new postings retry failures or start a local worker."""
    if not detected_gap and since > ranges.rebuild_through(user_id):
        return False
    job, created = SnapshotRebuild.objects.get_or_create(
        user_id=user_id, defaults={"from_date": since}
    )
    retry = bool(job.error)
    if retry and detected_gap:
        return False
    start_replay = job.from_date is None
    if not created:
        if job.from_date is not None and since >= job.from_date and not retry:
            return False
        job.from_date = min(since, job.from_date) if job.from_date else since
        job.error = ""
        job.save()
    if not detected_gap and (created or retry or start_replay):
        _dispatch(user_id)
    return True


def _save_work(job: SnapshotRebuild) -> None:
    if job.from_date is None and job.quote_request is None:
        job.delete()
    else:
        job.save()


def _include_quotes(user: User, job: SnapshotRebuild, days: list[date]) -> bool:
    """Coalesce the successful prefix across batches before contacting any provider."""
    if not days or not needs_snapshot_sync(user, (days[0], days[-1])):
        return False
    job.quote_from = min(job.quote_from or days[0], days[0])
    job.quote_to = max(job.quote_to or days[-1], days[-1])
    # A second replay can discover new gaps even inside the same date range.
    job.quote_request = uuid4()
    return True


def queue_day_quotes(user: User, day: date) -> None:
    """Merge a single historical close while its settlement still holds the book lock."""
    job = SnapshotRebuild.objects.filter(user=user).first() or SnapshotRebuild(user=user)
    if _include_quotes(user, job, [day]):
        job.save()
        _dispatch(user.pk)


def _advance(job: SnapshotRebuild, end: date, through: date, result: RecalculateResult) -> bool:
    """Commit progress with the completed prefix, never past a failed calendar day."""
    if result["skipped"]:
        failure = result["skipped"][0]
        if job.from_date is not None and failure["date"] >= job.from_date:
            job.from_date = failure["date"]
            job.error = failure["reason"]
        job.save()
        return False
    job.from_date = None if end >= through else end + ONE_DAY
    job.error = ""
    _save_work(job)
    return job.from_date is not None


def _days(start: date, end: date) -> list[date]:
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]


def recalculate_range(user: User, start: date, end: date) -> RecalculateResult:
    """Only advance queued work when a manual repair covers the pending prefix."""
    with range_transaction(user):
        job = SnapshotRebuild.objects.filter(user=user).first() or SnapshotRebuild(user=user)
        covers = job.from_date is not None and start <= job.from_date <= end
        result = recalculate_days(user, _days(start, end), ensure_previous=job.from_date == start)
        dispatch = _include_quotes(user, job, result["recalculated"])
        if covers:
            retry = bool(job.error)
            remains = _advance(job, end, ranges.rebuild_through(user.pk), result)
            dispatch |= (retry and remains) or (not remains and job.quote_request is not None)
        elif dispatch:
            job.save()
        if dispatch:
            _dispatch(user.pk)
        return result


def _run_batch(user: User, job: SnapshotRebuild) -> bool:
    if job.from_date is None:
        return False
    through = ranges.rebuild_through(user.pk)
    if job.from_date > through:
        job.from_date = None
        _save_work(job)
        return False
    end = min(job.from_date + timedelta(days=BATCH_SIZE - 1), through)
    try:
        with transaction.atomic():
            result = recalculate_days(user, _days(job.from_date, end), ensure_previous=True)
    except Exception:  # noqa: BLE001 -- isolate one book and retain the last committed prefix
        logger.exception("Snapshot replay failed for book %s from %s", user.pk, job.from_date)
        job.error = "本次计算未完成，请稍后手动重算。"
        job.save()
        return False
    _include_quotes(user, job, result["recalculated"])
    return _advance(job, end, through, result)


def _sync_pending(user: User) -> bool:
    """Fetch outside both replay locks. Acknowledge only the request we actually handled."""
    with quote_worker_lock(user.pk) as acquired:
        if not acquired:
            return False
        job = SnapshotRebuild.objects.filter(user=user).first()
        if not job or job.quote_from is None or job.quote_to is None:
            return False
        if job.from_date and not job.error:
            return True
        try:
            sync_snapshot_quotes(user, (job.quote_from, job.quote_to))
        except DatabaseError:
            raise
        except Exception:  # noqa: BLE001 -- never roll back completed days or loop on a bad source
            logger.exception("Snapshot quote sync failed for book %s", user.pk)
        with locked_book(user.pk):
            current = SnapshotRebuild.objects.filter(user=user).first()
            if not current:
                return False
            if current.quote_request != job.quote_request:
                return True
            current.quote_request = current.quote_from = current.quote_to = None
            _save_work(current)
            return current.from_date is not None and not current.error


def run_rebuild(user_id: int) -> None:
    """Reread the pending range after acquiring both locks, even on a second worker."""
    user = User.objects.filter(pk=user_id).first()
    if user is None:
        return
    while True:
        with range_transaction(user):
            job = SnapshotRebuild.objects.filter(user=user).first()
            if not job:
                return
            if not job.error and _run_batch(user, job):
                continue
            if not job.quote_request:
                return
        if not _sync_pending(user):
            return

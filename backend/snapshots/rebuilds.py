"""Durable per-account replay for ledger changes, missing closes and quote revisions."""

import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from functools import partial
from uuid import uuid4

from django.conf import settings
from django.contrib.auth.models import User
from django.db import DatabaseError, connections, transaction

from accounts.locks import lock_users, locked_book
from market_data.calendar import ONE_DAY
from market_data.services.quotes import QuoteBatch
from quote_sync.services import needs_snapshot_sync, sync_snapshot_quotes
from snapshots import ranges
from snapshots.locks import quote_worker_lock
from snapshots.models import SnapshotRebuild
from snapshots.quote_uses import affected_closes
from snapshots.repairs import repair_changed_quotes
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


def _queue_revisions(affected: dict[int, set[date]]) -> None:
    # The quote writer already holds the exclusive market lock. Book locks must
    # follow in a consistent order, including for a rate shared by many users.
    owners = lock_users(affected)
    jobs = SnapshotRebuild.objects.in_bulk(affected)
    pending = []
    for user in owners:
        job = jobs.get(user.pk) or SnapshotRebuild(user=user)
        # Dates covered by an earlier ledger edit are already part of its calendar replay.
        dates = sorted(
            set(job.reprice_dates).union(
                day for day in affected[user.pk] if not job.from_date or day < job.from_date
            )
        )
        if dates == job.reprice_dates and not job.error:
            continue
        if job.first_day is None or job.error:
            _dispatch(user.pk)
        job.reprice_dates = dates
        job.error = ""
        pending.append(job)
    SnapshotRebuild.objects.bulk_create(
        pending,
        update_conflicts=True,
        unique_fields=["user"],
        update_fields=["reprice_dates", "error", "updated_at"],
    )


def apply_quote_batch(*, batch: QuoteBatch, **_kwargs: object) -> None:
    """Queue complete valuations before gap repair turns provisional marks into complete ones."""
    if affected := affected_closes(batch):
        _queue_revisions(affected)
    # Preserve the existing atomic, in-place repair of still incomplete marks.
    repair_changed_quotes(batch=batch)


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
    start_replay = job.first_day is None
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
    if job.first_day is None and job.quote_request is None:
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


def _advance(job: SnapshotRebuild, through: date, result: RecalculateResult) -> bool:
    """Consume only successful dates, even when a manual request overlaps both kinds of work."""
    completed = set(result["recalculated"])
    if job.first_day in completed:
        job.error = ""
    if job.from_date in completed:
        end = result["recalculated"][-1]
        job.from_date = None if end >= through else end + ONE_DAY
    job.reprice_dates = [day for day in job.reprice_dates if day not in completed]
    if result["skipped"] and result["skipped"][0]["date"] == job.first_day:
        job.error = result["skipped"][0]["reason"]
    _save_work(job)
    return job.first_day is not None and not job.error


def _days(start: date, end: date) -> list[date]:
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]


def recalculate_range(user: User, start: date, end: date) -> RecalculateResult:
    """Only advance queued work when a manual repair covers the pending prefix."""
    with range_transaction(user):
        job = SnapshotRebuild.objects.filter(user=user).first() or SnapshotRebuild(user=user)
        covers = (job.from_date is not None and start <= job.from_date <= end) or any(
            start <= day <= end for day in job.reprice_dates
        )
        result = recalculate_days(user, _days(start, end), ensure_previous=job.from_date == start)
        dispatch = _include_quotes(user, job, result["recalculated"])
        if covers:
            retry = bool(job.error)
            remains = _advance(job, ranges.rebuild_through(user.pk), result)
            dispatch |= (retry and remains) or (not remains and job.quote_request is not None)
        elif dispatch:
            job.save()
        if dispatch:
            _dispatch(user.pk)
        return result


def _batch_days(job: SnapshotRebuild, through: date) -> list[date]:
    """Replay a contiguous block. A revision never fills an unrelated gap in history."""
    if job.from_date and job.from_date > through:
        job.from_date = None
    if job.from_date and job.first_day == job.from_date:
        return _days(job.from_date, min(job.from_date + timedelta(days=BATCH_SIZE - 1), through))
    days: list[date] = []
    for day in job.reprice_dates[:BATCH_SIZE]:
        if (job.from_date and day >= job.from_date) or (days and day != days[-1] + ONE_DAY):
            break
        days.append(day)
    return days


def _run_batch(user: User, job: SnapshotRebuild) -> bool:
    if job.first_day is None:
        return False
    through = ranges.rebuild_through(user.pk)
    days = _batch_days(job, through)
    if not days:
        _save_work(job)
        return False
    try:
        with transaction.atomic():
            calendar_replay = job.from_date == days[0]
            result = recalculate_days(
                user, days, ensure_previous=calendar_replay, reprice_only=not calendar_replay
            )
    except Exception:  # noqa: BLE001 -- isolate one book and retain the last committed prefix
        logger.exception("Snapshot replay failed for book %s from %s", user.pk, days[0])
        job.error = "本次计算未完成，请稍后手动重算。"
        job.save()
        return False
    _include_quotes(user, job, result["recalculated"])
    return _advance(job, through, result)


def _sync_pending(user: User) -> bool:
    """Fetch outside both replay locks. Acknowledge only the request we actually handled."""
    with quote_worker_lock(user.pk) as acquired:
        if not acquired:
            return False
        job = SnapshotRebuild.objects.filter(user=user).first()
        if not job or job.quote_from is None or job.quote_to is None:
            return False
        if job.first_day and not job.error:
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
            return current.first_day is not None and not current.error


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

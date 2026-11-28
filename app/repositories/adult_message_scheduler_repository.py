from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import and_, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    AdultMessageScheduleMode,
    AdultMessageScheduleRun,
    AdultMessageScheduleStatus,
    Device,
    F12EvidencePreparation,
    F12RawEvidenceCapture,
    Profile,
)


@dataclass(frozen=True)
class AdultMessageSeriesCandidate:
    profile_id: uuid.UUID
    device_id: uuid.UUID
    series_id: str
    time_zone: str
    measurement_version: str
    first_date: date
    last_date: date
    dates: frozenset[date]


class AdultMessageSchedulerRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def list_series_candidates(
        self, *, allowed_profile_ids: frozenset[uuid.UUID]
    ) -> list[AdultMessageSeriesCandidate]:
        if not allowed_profile_ids:
            return []
        rows = (
            await self.db.execute(
                select(
                    F12RawEvidenceCapture.profile_id,
                    F12RawEvidenceCapture.device_id,
                    F12EvidencePreparation.series_key,
                    F12RawEvidenceCapture.time_zone,
                    F12EvidencePreparation.measurement_version,
                    F12RawEvidenceCapture.local_date,
                )
                .join(
                    F12EvidencePreparation,
                    F12EvidencePreparation.evidence_id == F12RawEvidenceCapture.id,
                )
                .join(Profile, Profile.id == F12RawEvidenceCapture.profile_id)
                .join(Device, Device.id == F12RawEvidenceCapture.device_id)
                .where(
                    F12RawEvidenceCapture.evidence_state == "AVAILABLE",
                    F12RawEvidenceCapture.revision == 1,
                    F12RawEvidenceCapture.profile_id.in_(allowed_profile_ids),
                    Profile.active.is_(True),
                    Device.active.is_(True),
                    Device.profile_id == F12RawEvidenceCapture.profile_id,
                )
                .distinct()
                .order_by(
                    F12RawEvidenceCapture.profile_id.asc(),
                    F12EvidencePreparation.series_key.asc(),
                )
            )
        ).all()
        grouped: dict[tuple, set[date]] = {}
        for row in rows:
            grouped.setdefault(tuple(row[:5]), set()).add(row[5])
        return [
            AdultMessageSeriesCandidate(
                *identity,
                first_date=min(dates),
                last_date=max(dates),
                dates=frozenset(dates),
            )
            for identity, dates in grouped.items()
        ]

    async def ensure_run(
        self,
        *,
        candidate: AdultMessageSeriesCandidate,
        evaluation_date: date,
        discovered_local_date: date,
        recovery_until: datetime,
        mode: AdultMessageScheduleMode,
    ) -> AdultMessageScheduleRun:
        existing = await self.get_by_identity(
            profile_id=candidate.profile_id,
            series_id=candidate.series_id,
            evaluation_date=evaluation_date,
            mode=mode,
        )
        if existing is not None:
            self._validate_candidate(existing, candidate)
            return existing
        run = AdultMessageScheduleRun(
            profile_id=candidate.profile_id,
            device_id=candidate.device_id,
            series_id=candidate.series_id,
            time_zone=candidate.time_zone,
            measurement_version=candidate.measurement_version,
            evaluation_date=evaluation_date,
            discovered_local_date=discovered_local_date,
            recovery_until=recovery_until,
            mode=mode,
            status=AdultMessageScheduleStatus.PENDING,
        )
        self.db.add(run)
        try:
            await self.db.commit()
        except IntegrityError:
            await self.db.rollback()
            existing = await self.get_by_identity(
                profile_id=candidate.profile_id,
                series_id=candidate.series_id,
                evaluation_date=evaluation_date,
                mode=mode,
            )
            if existing is None:
                raise
            self._validate_candidate(existing, candidate)
            return existing
        await self.db.refresh(run)
        return run

    async def get(self, run_id: uuid.UUID) -> AdultMessageScheduleRun | None:
        return await self.db.scalar(
            select(AdultMessageScheduleRun)
            .where(AdultMessageScheduleRun.id == run_id)
            .execution_options(populate_existing=True)
        )

    async def get_by_identity(
        self,
        *,
        profile_id: uuid.UUID,
        series_id: str,
        evaluation_date: date,
        mode: AdultMessageScheduleMode,
    ) -> AdultMessageScheduleRun | None:
        return await self.db.scalar(
            select(AdultMessageScheduleRun).where(
                AdultMessageScheduleRun.profile_id == profile_id,
                AdultMessageScheduleRun.series_id == series_id,
                AdultMessageScheduleRun.evaluation_date == evaluation_date,
                AdultMessageScheduleRun.mode == mode,
            )
        )

    async def claim_next(
        self,
        *,
        allowed_profile_ids: frozenset[uuid.UUID],
        worker_id: str,
        modes: tuple[AdultMessageScheduleMode, ...],
        lease_seconds: int,
        max_attempts: int,
        now: datetime | None = None,
    ) -> AdultMessageScheduleRun | None:
        if not modes or not allowed_profile_ids:
            return None
        now = (now or datetime.now(UTC)).astimezone(UTC)
        due = or_(
            AdultMessageScheduleRun.next_attempt_at.is_(None),
            AdultMessageScheduleRun.next_attempt_at <= now,
        )
        claimable = and_(
            AdultMessageScheduleRun.profile_id.in_(allowed_profile_ids),
            AdultMessageScheduleRun.mode.in_(modes),
            AdultMessageScheduleRun.recovery_until >= now,
            or_(
                AdultMessageScheduleRun.status == AdultMessageScheduleStatus.PENDING,
                and_(
                    AdultMessageScheduleRun.status
                    == AdultMessageScheduleStatus.BLOCKED,
                    AdultMessageScheduleRun.retryable.is_(True),
                    due,
                ),
                and_(
                    AdultMessageScheduleRun.status
                    == AdultMessageScheduleStatus.TECHNICAL_ERROR,
                    AdultMessageScheduleRun.retryable.is_(True),
                    AdultMessageScheduleRun.attempts < max_attempts,
                    due,
                ),
                and_(
                    AdultMessageScheduleRun.status
                    == AdultMessageScheduleStatus.PROCESSING,
                    AdultMessageScheduleRun.lease_expires_at.is_not(None),
                    AdultMessageScheduleRun.lease_expires_at <= now,
                ),
            ),
        )
        candidate_ids = list(
            (
                await self.db.scalars(
                    select(AdultMessageScheduleRun.id)
                    .where(claimable)
                    .order_by(
                        AdultMessageScheduleRun.evaluation_date.asc(),
                        AdultMessageScheduleRun.created_at.asc(),
                        AdultMessageScheduleRun.id.asc(),
                    )
                    .limit(10)
                )
            ).all()
        )
        for candidate_id in candidate_ids:
            claimed_id = await self.db.scalar(
                update(AdultMessageScheduleRun)
                .where(AdultMessageScheduleRun.id == candidate_id, claimable)
                .values(
                    status=AdultMessageScheduleStatus.PROCESSING,
                    attempts=AdultMessageScheduleRun.attempts + 1,
                    retryable=False,
                    next_attempt_at=None,
                    lease_owner=worker_id,
                    lease_expires_at=now + timedelta(seconds=lease_seconds),
                    updated_at=now,
                )
                .returning(AdultMessageScheduleRun.id)
                .execution_options(synchronize_session=False)
            )
            if claimed_id is not None:
                await self.db.commit()
                return await self.get(claimed_id)
            await self.db.rollback()
        await self.db.rollback()
        return None

    async def link_evaluation_job(
        self,
        run_id: uuid.UUID,
        *,
        worker_id: str,
        evaluation_job_id: uuid.UUID,
    ) -> AdultMessageScheduleRun:
        run = await self._owned(run_id, worker_id)
        if run.evaluation_job_id not in (None, evaluation_job_id):
            raise RuntimeError("weekly schedule run references a different evaluation")
        run.evaluation_job_id = evaluation_job_id
        await self.db.commit()
        await self.db.refresh(run)
        return run

    async def mark_ready(
        self, run_id: uuid.UUID, *, worker_id: str, diagnostic: dict
    ) -> AdultMessageScheduleRun:
        return await self._finish(
            run_id,
            worker_id=worker_id,
            status=AdultMessageScheduleStatus.READY,
            diagnostic=diagnostic,
        )

    async def mark_blocked(
        self,
        run_id: uuid.UUID,
        *,
        worker_id: str,
        diagnostic: dict,
        blocker_codes: list[str],
        retry_seconds: int,
        now: datetime | None = None,
    ) -> AdultMessageScheduleRun:
        run = await self._owned(run_id, worker_id)
        now = (now or datetime.now(UTC)).astimezone(UTC)
        can_retry = now < self._utc(run.recovery_until)
        run.status = AdultMessageScheduleStatus.BLOCKED
        run.diagnostic = diagnostic
        run.blocker_codes = blocker_codes
        run.retryable = can_retry
        run.next_attempt_at = (
            now + timedelta(seconds=retry_seconds) if can_retry else None
        )
        self._release(run, now=now)
        await self.db.commit()
        await self.db.refresh(run)
        return run

    async def mark_completed(
        self, run_id: uuid.UUID, *, worker_id: str, diagnostic: dict
    ) -> AdultMessageScheduleRun:
        return await self._finish(
            run_id,
            worker_id=worker_id,
            status=AdultMessageScheduleStatus.COMPLETED,
            diagnostic=diagnostic,
            completed_at=datetime.now(UTC),
        )

    async def mark_manual_review(
        self,
        run_id: uuid.UUID,
        *,
        worker_id: str,
        code: str,
        message: str,
        diagnostic: dict | None = None,
    ) -> AdultMessageScheduleRun:
        return await self._finish(
            run_id,
            worker_id=worker_id,
            status=AdultMessageScheduleStatus.MANUAL_REVIEW,
            diagnostic=diagnostic,
            code=code,
            message=message,
        )

    async def mark_technical_error(
        self,
        run_id: uuid.UUID,
        *,
        worker_id: str,
        code: str,
        message: str,
        retryable: bool,
        retry_seconds: int,
        max_attempts: int,
        diagnostic: dict | None = None,
        now: datetime | None = None,
    ) -> AdultMessageScheduleRun:
        run = await self._owned(run_id, worker_id)
        now = (now or datetime.now(UTC)).astimezone(UTC)
        can_retry = (
            retryable
            and run.attempts < max_attempts
            and now < self._utc(run.recovery_until)
        )
        run.status = AdultMessageScheduleStatus.TECHNICAL_ERROR
        run.diagnostic = diagnostic
        run.retryable = can_retry
        run.next_attempt_at = (
            now + timedelta(seconds=retry_seconds) if can_retry else None
        )
        run.last_error_code = code[:100]
        run.last_error_message = message[:500]
        self._release(run, now=now)
        await self.db.commit()
        await self.db.refresh(run)
        return run

    async def _finish(
        self,
        run_id: uuid.UUID,
        *,
        worker_id: str,
        status: AdultMessageScheduleStatus,
        diagnostic: dict | None = None,
        code: str | None = None,
        message: str | None = None,
        completed_at: datetime | None = None,
    ) -> AdultMessageScheduleRun:
        run = await self._owned(run_id, worker_id)
        now = datetime.now(UTC)
        run.status = status
        run.diagnostic = diagnostic
        run.blocker_codes = (
            [item["code"] for item in diagnostic.get("blockers", [])]
            if diagnostic is not None
            else None
        )
        run.retryable = False
        run.next_attempt_at = None
        run.last_error_code = code[:100] if code else None
        run.last_error_message = message[:500] if message else None
        run.completed_at = completed_at
        self._release(run, now=now)
        await self.db.commit()
        await self.db.refresh(run)
        return run

    async def _owned(
        self, run_id: uuid.UUID, worker_id: str
    ) -> AdultMessageScheduleRun:
        run = await self.get(run_id)
        if run is None or run.lease_owner != worker_id:
            raise RuntimeError("weekly scheduler lease was lost")
        return run

    @staticmethod
    def _release(run: AdultMessageScheduleRun, *, now: datetime) -> None:
        run.lease_owner = None
        run.lease_expires_at = None
        run.updated_at = now

    @staticmethod
    def _validate_candidate(
        run: AdultMessageScheduleRun, candidate: AdultMessageSeriesCandidate
    ) -> None:
        if (
            run.device_id != candidate.device_id
            or run.time_zone != candidate.time_zone
            or run.measurement_version != candidate.measurement_version
        ):
            raise RuntimeError("weekly series identity changed for an existing run")

    @staticmethod
    def _utc(value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

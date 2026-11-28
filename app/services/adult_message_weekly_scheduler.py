from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import (
    AdultMessageEvaluationJobStatus,
    AdultMessageScheduleMode,
)
from app.repositories.adult_message_evaluation_repository import (
    AdultMessageEvaluationRepository,
)
from app.repositories.adult_message_scheduler_repository import (
    AdultMessageSchedulerRepository,
    AdultMessageSeriesCandidate,
)
from app.repositories.adult_message_window_repository import (
    AdultMessageWindowRepository,
)
from app.services.adult_message_evaluation_service import (
    AdultMessageEvaluationContentConflictError,
    AdultMessageEvaluationNotFoundError,
    AdultMessageEvaluationPendingError,
    AdultMessageEvaluationProfileError,
    AdultMessageEvaluationRetryError,
    AdultMessageEvaluationService,
)
from app.services.adult_message_weekly_producer import (
    AdultMessageWeeklyProducer,
    AdultMessageWeeklyProductionContractError,
)
from app.services.adult_message_window_service import AdultMessageWindowService
from app.services.adult_messages_client import AdultMessagesClient


logger = logging.getLogger(__name__)


class AdultMessageWeeklySchedulerService:
    """Discover, diagnose and optionally transport bounded local-Monday windows."""

    def __init__(
        self,
        db: AsyncSession,
        analytics_client: AdultMessagesClient,
        *,
        recovery_days: int,
        blocked_retry_seconds: int,
        technical_retry_seconds: int,
        max_attempts: int,
        allowed_profile_ids: frozenset[uuid.UUID],
    ):
        self.db = db
        self.runs = AdultMessageSchedulerRepository(db)
        self.window_service = AdultMessageWindowService(
            AdultMessageWindowRepository(db)
        )
        self.evaluations = AdultMessageEvaluationService(
            AdultMessageEvaluationRepository(db), analytics_client
        )
        self.producer = AdultMessageWeeklyProducer(
            self.window_service, self.evaluations
        )
        self.recovery_days = recovery_days
        self.blocked_retry_seconds = blocked_retry_seconds
        self.technical_retry_seconds = technical_retry_seconds
        self.max_attempts = max_attempts
        self.allowed_profile_ids = allowed_profile_ids

    async def discover(
        self,
        *,
        modes: tuple[AdultMessageScheduleMode, ...],
        now: datetime | None = None,
    ) -> int:
        now = self._utc(now or datetime.now(UTC))
        created = 0
        for candidate in await self.runs.list_series_candidates(
            allowed_profile_ids=self.allowed_profile_ids
        ):
            try:
                zone = ZoneInfo(candidate.time_zone)
            except (ZoneInfoNotFoundError, ValueError):
                logger.error(
                    "Ignoring weekly candidate with invalid IANA time zone",
                    extra={"series_id": candidate.series_id},
                )
                continue
            local_today = now.astimezone(zone).date()
            for evaluation_date in self._evaluation_dates(
                local_today, recovery_days=self.recovery_days
            ):
                if not self._overlaps_window(candidate, evaluation_date):
                    continue
                recovery_until = datetime.combine(
                    evaluation_date + timedelta(days=self.recovery_days + 1),
                    time.min,
                    tzinfo=zone,
                ).astimezone(UTC)
                for mode in modes:
                    existing = await self.runs.get_by_identity(
                        profile_id=candidate.profile_id,
                        series_id=candidate.series_id,
                        evaluation_date=evaluation_date,
                        mode=mode,
                    )
                    await self.runs.ensure_run(
                        candidate=candidate,
                        evaluation_date=evaluation_date,
                        discovered_local_date=local_today,
                        recovery_until=recovery_until,
                        mode=mode,
                    )
                    created += existing is None
        return created

    async def process(
        self,
        run_id: uuid.UUID,
        *,
        worker_id: str,
        now: datetime | None = None,
    ) -> None:
        run = await self.runs.get(run_id)
        if run is None or run.lease_owner != worker_id:
            return
        diagnostic_dict = None
        try:
            diagnostic = await self.window_service.diagnose(
                profile_id=run.profile_id,
                evaluation_date=run.evaluation_date,
            )
            diagnostic_dict = diagnostic.model_dump(mode="json")
            if not self._matches_candidate(run, diagnostic):
                await self.runs.mark_blocked(
                    run_id,
                    worker_id=worker_id,
                    diagnostic=diagnostic_dict,
                    blocker_codes=[
                        *[item.code for item in diagnostic.blockers],
                        "SCHEDULER_SERIES_IDENTITY_MISMATCH",
                    ],
                    retry_seconds=self.blocked_retry_seconds,
                    now=now,
                )
                return
            if not diagnostic.evaluation_ready:
                await self.runs.mark_blocked(
                    run_id,
                    worker_id=worker_id,
                    diagnostic=diagnostic_dict,
                    blocker_codes=[item.code for item in diagnostic.blockers],
                    retry_seconds=self.blocked_retry_seconds,
                    now=now,
                )
                return
            if run.mode == AdultMessageScheduleMode.SHADOW:
                await self.runs.mark_ready(
                    run_id,
                    worker_id=worker_id,
                    diagnostic=diagnostic_dict,
                )
                return

            produced = await self.producer.produce_diagnostic(diagnostic)
            if produced.job is None:
                raise AdultMessageWeeklyProductionContractError(
                    "ready scheduler diagnosis did not produce an evaluation job"
                )
            job = produced.job
            await self.runs.link_evaluation_job(
                run_id,
                worker_id=worker_id,
                evaluation_job_id=job.id,
            )
            if job.status == AdultMessageEvaluationJobStatus.PENDING:
                job = await self.evaluations.execute(job.id)
            elif job.status == AdultMessageEvaluationJobStatus.TECHNICAL_ERROR:
                if not job.retryable:
                    await self._manual_job_state(
                        run_id, worker_id, job.status, diagnostic_dict
                    )
                    return
                job = await self.evaluations.execute(job.id, retry=True)
            elif job.status == AdultMessageEvaluationJobStatus.SENDING:
                await self.runs.mark_manual_review(
                    run_id,
                    worker_id=worker_id,
                    code="adult_message_result_uncertain",
                    message=(
                        "Evaluation job is SENDING; reconcile its request_id "
                        "before any explicit retry"
                    ),
                    diagnostic=diagnostic_dict,
                )
                return
            elif job.status == AdultMessageEvaluationJobStatus.PROCESSED:
                await self.runs.mark_completed(
                    run_id,
                    worker_id=worker_id,
                    diagnostic=diagnostic_dict,
                )
                return
            else:
                await self._manual_job_state(
                    run_id, worker_id, job.status, diagnostic_dict
                )
                return

            if job.status == AdultMessageEvaluationJobStatus.PROCESSED:
                await self.runs.mark_completed(
                    run_id,
                    worker_id=worker_id,
                    diagnostic=diagnostic_dict,
                )
            elif (
                job.status == AdultMessageEvaluationJobStatus.TECHNICAL_ERROR
                and job.retryable
            ):
                await self.runs.mark_technical_error(
                    run_id,
                    worker_id=worker_id,
                    code=job.last_error_code or "adult_message_transport_error",
                    message=job.last_error_message or "Analytics evaluation failed",
                    retryable=True,
                    retry_seconds=self.technical_retry_seconds,
                    max_attempts=self.max_attempts,
                    diagnostic=diagnostic_dict,
                    now=now,
                )
            else:
                await self._manual_job_state(
                    run_id, worker_id, job.status, diagnostic_dict
                )
        except AdultMessageEvaluationPendingError as exc:
            await self.runs.mark_technical_error(
                run_id,
                worker_id=worker_id,
                code="adult_message_profile_operation_pending",
                message=str(exc) or type(exc).__name__,
                retryable=True,
                retry_seconds=self.technical_retry_seconds,
                max_attempts=self.max_attempts,
                diagnostic=diagnostic_dict,
                now=now,
            )
        except (
            AdultMessageEvaluationContentConflictError,
            AdultMessageEvaluationNotFoundError,
            AdultMessageEvaluationProfileError,
            AdultMessageEvaluationRetryError,
            AdultMessageWeeklyProductionContractError,
        ) as exc:
            await self.runs.mark_manual_review(
                run_id,
                worker_id=worker_id,
                code="adult_message_manual_reconciliation_required",
                message=str(exc) or type(exc).__name__,
                diagnostic=diagnostic_dict,
            )
        except SQLAlchemyError as exc:
            await self.db.rollback()
            await self.runs.mark_technical_error(
                run_id,
                worker_id=worker_id,
                code="adult_message_scheduler_database_error",
                message=type(exc).__name__,
                retryable=True,
                retry_seconds=self.technical_retry_seconds,
                max_attempts=self.max_attempts,
                diagnostic=diagnostic_dict,
                now=now,
            )
        except Exception as exc:
            logger.exception("Unexpected weekly adult-message scheduler failure")
            await self.db.rollback()
            await self.runs.mark_technical_error(
                run_id,
                worker_id=worker_id,
                code="adult_message_scheduler_unexpected_error",
                message=type(exc).__name__,
                retryable=True,
                retry_seconds=self.technical_retry_seconds,
                max_attempts=self.max_attempts,
                diagnostic=diagnostic_dict,
                now=now,
            )

    async def _manual_job_state(
        self,
        run_id: uuid.UUID,
        worker_id: str,
        status: AdultMessageEvaluationJobStatus,
        diagnostic: dict,
    ) -> None:
        await self.runs.mark_manual_review(
            run_id,
            worker_id=worker_id,
            code="adult_message_job_not_automatically_retryable",
            message=f"Evaluation job is {status.value}",
            diagnostic=diagnostic,
        )

    @staticmethod
    def _matches_candidate(run, diagnostic) -> bool:
        selected = diagnostic.selected_series
        return (
            selected is not None
            and selected.series_id == run.series_id
            and selected.device_id == run.device_id
            and selected.time_zone == run.time_zone
            and selected.measurement_version == run.measurement_version
        )

    @staticmethod
    def _overlaps_window(
        candidate: AdultMessageSeriesCandidate, evaluation_date: date
    ) -> bool:
        return (
            any(
                evaluation_date - timedelta(days=28)
                <= day
                <= evaluation_date - timedelta(days=1)
                for day in candidate.dates
            )
        )

    @staticmethod
    def _evaluation_dates(local_today: date, *, recovery_days: int) -> list[date]:
        latest_monday = local_today - timedelta(days=local_today.weekday())
        dates = []
        candidate = latest_monday
        while (local_today - candidate).days <= recovery_days:
            dates.append(candidate)
            candidate -= timedelta(days=7)
        return dates

    @staticmethod
    def _utc(value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)


class AdultMessageWeeklySchedulerWorker:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        analytics_service_url: str,
        analytics_service_token: str,
        analytics_timeout_seconds: float,
        shadow_enabled: bool,
        real_enabled: bool,
        poll_seconds: float,
        lease_seconds: int,
        recovery_days: int,
        blocked_retry_seconds: int,
        technical_retry_seconds: int,
        max_attempts: int,
        allowed_profile_ids: frozenset[uuid.UUID],
    ):
        self.session_factory = session_factory
        self.analytics_service_url = analytics_service_url
        self.analytics_service_token = analytics_service_token
        self.analytics_timeout_seconds = analytics_timeout_seconds
        self.shadow_enabled = shadow_enabled
        self.real_enabled = real_enabled
        self.poll_seconds = poll_seconds
        self.lease_seconds = lease_seconds
        self.recovery_days = recovery_days
        self.blocked_retry_seconds = blocked_retry_seconds
        self.technical_retry_seconds = technical_retry_seconds
        self.max_attempts = max_attempts
        self.allowed_profile_ids = allowed_profile_ids
        self.worker_id = str(uuid.uuid4())
        self.stop_event = asyncio.Event()

    @property
    def modes(self) -> tuple[AdultMessageScheduleMode, ...]:
        modes = []
        if self.shadow_enabled:
            modes.append(AdultMessageScheduleMode.SHADOW)
        if self.real_enabled:
            modes.append(AdultMessageScheduleMode.REAL)
        return tuple(modes)

    async def run_once(self, *, now: datetime | None = None) -> bool:
        async with self.session_factory() as db:
            client = AdultMessagesClient(
                self.analytics_service_url,
                self.analytics_service_token,
                self.analytics_timeout_seconds,
            )
            service = AdultMessageWeeklySchedulerService(
                db,
                client,
                recovery_days=self.recovery_days,
                blocked_retry_seconds=self.blocked_retry_seconds,
                technical_retry_seconds=self.technical_retry_seconds,
                max_attempts=self.max_attempts,
                allowed_profile_ids=self.allowed_profile_ids,
            )
            await service.discover(modes=self.modes, now=now)
            run = await AdultMessageSchedulerRepository(db).claim_next(
                allowed_profile_ids=self.allowed_profile_ids,
                worker_id=self.worker_id,
                modes=self.modes,
                lease_seconds=self.lease_seconds,
                max_attempts=self.max_attempts,
                now=now,
            )
            if run is None:
                return False
            await service.process(run.id, worker_id=self.worker_id, now=now)
            return True

    async def run_forever(self) -> None:
        while not self.stop_event.is_set():
            try:
                if await self.run_once():
                    continue
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Weekly adult-message scheduler iteration failed")
            try:
                await asyncio.wait_for(
                    self.stop_event.wait(), timeout=self.poll_seconds
                )
            except TimeoutError:
                pass

    def stop(self) -> None:
        self.stop_event.set()

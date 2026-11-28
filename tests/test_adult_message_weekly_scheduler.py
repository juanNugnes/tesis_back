import asyncio
import os
import uuid
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import Settings
from app.db.models import (
    AdultAccount,
    AdultMessageEvaluationJob,
    AdultMessageEvaluationJobStatus,
    AdultMessageScheduleMode,
    AdultMessageScheduleRun,
    AdultMessageScheduleStatus,
    AdultWeeklyDeclaration,
    Consent,
    ConsentPurpose,
    ConsentPurposeType,
    ConsentStatus,
)
from app.repositories.adult_message_scheduler_repository import (
    AdultMessageSchedulerRepository,
)
from app.services.adult_message_weekly_scheduler import (
    AdultMessageWeeklySchedulerService,
    AdultMessageWeeklySchedulerWorker,
)
from app.services.adult_messages_client import AdultMessagesClient
from test_adult_message_evaluations import ControlledAnalytics, TOKEN
from test_adult_message_weekly_producer import (
    _add_historical_prerequisites,
    _add_verified_window,
    _profile_device_adult,
)
from test_adult_message_window_service import (
    EVALUATION_DATE,
    SERIES_A,
    SERIES_B,
    WINDOW_START,
    add_evidence,
    create_profile,
)


def scheduler_service(db, analytics, *profiles):
    client = AdultMessagesClient(
        "http://analytics.test",
        TOKEN,
        2.5,
        transport=httpx.MockTransport(analytics),
    )
    return AdultMessageWeeklySchedulerService(
        db,
        client,
        recovery_days=6,
        blocked_retry_seconds=1,
        technical_retry_seconds=1,
        max_attempts=3,
        allowed_profile_ids=frozenset(profile.id for profile in profiles),
    )


async def add_ready_window(db, *, recent_minutes=120):
    profile, device = await create_profile(db, alias="Weekly scheduler")
    adult = AdultAccount(email=f"scheduler-{uuid.uuid4()}@example.com")
    db.add(adult)
    await db.flush()
    for offset in range(28):
        await add_evidence(
            db,
            profile,
            device,
            WINDOW_START + timedelta(days=offset),
            minutes=60.0 if offset < 14 else float(recent_minutes),
            quality_verified=True,
        )
    db.add(
        AdultWeeklyDeclaration(
            profile_id=profile.id,
            device_id=device.id,
            created_by_adult_id=adult.id,
            revision=1,
            time_zone="UTC",
            effective_from=WINDOW_START,
            effective_to=EVALUATION_DATE - timedelta(days=1),
            assignment_verified=True,
            shared_phone=False,
            context_declared=False,
            created_at=datetime(2026, 1, 4, tzinfo=UTC),
        )
    )
    consent = Consent(
        adult_id=adult.id,
        profile_id=profile.id,
        status=ConsentStatus.ACTIVE,
        privacy_notice_version="scheduler-test",
        granted_at=datetime(2026, 1, 4, tzinfo=UTC),
    )
    consent.purposes = [
        ConsentPurpose(purpose=ConsentPurposeType.USAGE_MONITORING)
    ]
    db.add(consent)
    await db.commit()
    return profile, device, adult


async def discover_and_claim(db, service, *, mode, worker_id="scheduler-1", now=None):
    await service.discover(modes=(mode,), now=now)
    run = await AdultMessageSchedulerRepository(db).claim_next(
        allowed_profile_ids=service.allowed_profile_ids,
        worker_id=worker_id,
        modes=(mode,),
        lease_seconds=60,
        max_attempts=3,
        now=now,
    )
    assert run is not None
    return run


def test_weekly_scheduler_flags_are_disabled_by_default():
    settings = Settings()
    assert settings.adult_messages_weekly_shadow_enabled is False
    assert settings.adult_messages_weekly_real_enabled is False
    assert settings.adult_messages_weekly_profiles == frozenset()


def test_weekly_profile_allowlist_is_strict_and_fails_closed():
    first = uuid.uuid4()
    second = uuid.uuid4()
    settings = Settings(
        adult_messages_weekly_profile_ids=f"{first}, {second}, {first}"
    )
    assert settings.adult_messages_weekly_profiles == frozenset({first, second})
    invalid = Settings(adult_messages_weekly_profile_ids=f"{first},invalid")
    assert invalid.adult_messages_weekly_profiles == frozenset()


@pytest.mark.asyncio
async def test_scheduler_discovery_and_claim_exclude_non_allowlisted_profiles(
    db_session,
):
    included, included_device = await create_profile(
        db_session, alias="Weekly allowlisted"
    )
    excluded, excluded_device = await create_profile(
        db_session, alias="Weekly excluded"
    )
    await add_evidence(db_session, included, included_device, WINDOW_START)
    await add_evidence(
        db_session,
        excluded,
        excluded_device,
        WINDOW_START,
        series_id=SERIES_B,
    )
    await db_session.commit()
    now = datetime(2026, 2, 2, 12, tzinfo=UTC)
    included_service = scheduler_service(
        db_session, ControlledAnalytics(), included
    )

    await included_service.discover(
        modes=(AdultMessageScheduleMode.SHADOW,), now=now
    )
    discovered = list(
        (await db_session.scalars(select(AdultMessageScheduleRun))).all()
    )
    assert [run.profile_id for run in discovered] == [included.id]

    excluded_service = scheduler_service(
        db_session, ControlledAnalytics(), excluded
    )
    await excluded_service.discover(
        modes=(AdultMessageScheduleMode.SHADOW,), now=now
    )
    claimed = await AdultMessageSchedulerRepository(db_session).claim_next(
        allowed_profile_ids=frozenset({included.id}),
        worker_id="allowlisted-scheduler",
        modes=(AdultMessageScheduleMode.SHADOW,),
        lease_seconds=60,
        max_attempts=3,
        now=now,
    )
    excluded_run = await db_session.scalar(
        select(AdultMessageScheduleRun).where(
            AdultMessageScheduleRun.profile_id == excluded.id
        )
    )

    assert claimed.profile_id == included.id
    assert excluded_run.status == AdultMessageScheduleStatus.PENDING
    assert excluded_run.attempts == 0
    assert await AdultMessageSchedulerRepository(db_session).claim_next(
        allowed_profile_ids=frozenset(),
        worker_id="empty-allowlist-scheduler",
        modes=(AdultMessageScheduleMode.SHADOW, AdultMessageScheduleMode.REAL),
        lease_seconds=60,
        max_attempts=3,
        now=now,
    ) is None
    second_allowed = await AdultMessageSchedulerRepository(db_session).claim_next(
        allowed_profile_ids=frozenset({included.id, excluded.id}),
        worker_id="multi-profile-scheduler",
        modes=(AdultMessageScheduleMode.SHADOW,),
        lease_seconds=60,
        max_attempts=3,
        now=now,
    )
    assert second_allowed.profile_id == excluded.id


def test_local_monday_selection_is_bounded():
    select_dates = AdultMessageWeeklySchedulerService._evaluation_dates
    assert select_dates(date(2026, 2, 2), recovery_days=0) == [date(2026, 2, 2)]
    assert select_dates(date(2026, 2, 5), recovery_days=2) == []
    assert select_dates(date(2026, 2, 5), recovery_days=3) == [date(2026, 2, 2)]
    assert select_dates(date(2026, 2, 2), recovery_days=7) == [
        date(2026, 2, 2),
        date(2026, 1, 26),
    ]


@pytest.mark.asyncio
async def test_discovery_uses_each_series_iana_local_date_at_utc_midnight(db_session):
    east_profile, east_device = await create_profile(db_session, alias="UTC+14")
    west_profile, west_device = await create_profile(db_session, alias="UTC-8")
    await add_evidence(
        db_session,
        east_profile,
        east_device,
        date(2026, 1, 5),
        time_zone="Pacific/Kiritimati",
    )
    await add_evidence(
        db_session,
        west_profile,
        west_device,
        date(2026, 1, 5),
        series_id=SERIES_B,
        time_zone="America/Los_Angeles",
    )
    await db_session.commit()
    service = scheduler_service(
        db_session, ControlledAnalytics(), east_profile, west_profile
    )

    await service.discover(
        modes=(AdultMessageScheduleMode.SHADOW,),
        now=datetime(2026, 2, 2, 0, 30, tzinfo=UTC),
    )
    runs = list((await db_session.scalars(select(AdultMessageScheduleRun))).all())
    by_profile = {run.profile_id: run for run in runs}

    assert by_profile[east_profile.id].evaluation_date == date(2026, 2, 2)
    assert by_profile[east_profile.id].discovered_local_date == date(2026, 2, 2)
    assert by_profile[west_profile.id].evaluation_date == date(2026, 1, 26)
    assert by_profile[west_profile.id].discovered_local_date == date(2026, 2, 1)


@pytest.mark.asyncio
async def test_shadow_mode_records_blockers_without_job_or_http(db_session):
    profile, device = await create_profile(db_session)
    await add_evidence(db_session, profile, device, WINDOW_START)
    await db_session.commit()
    analytics = ControlledAnalytics()
    service = scheduler_service(db_session, analytics, profile)
    run = await discover_and_claim(
        db_session,
        service,
        mode=AdultMessageScheduleMode.SHADOW,
        now=datetime(2026, 2, 2, 12, tzinfo=UTC),
    )
    run_id = run.id

    await service.process(
        run_id,
        worker_id="scheduler-1",
        now=datetime(2026, 2, 2, 12, tzinfo=UTC),
    )
    result = await AdultMessageSchedulerRepository(db_session).get(run_id)

    assert result.status == AdultMessageScheduleStatus.BLOCKED
    assert "F12_DAYS_UNAVAILABLE" in result.blocker_codes
    assert result.diagnostic["evaluation_ready"] is False
    assert result.retryable is True
    assert result.evaluation_job_id is None
    assert analytics.calls == []
    assert await db_session.scalar(
        select(func.count(AdultMessageEvaluationJob.id))
    ) == 0

    retry = await AdultMessageSchedulerRepository(db_session).claim_next(
        allowed_profile_ids=service.allowed_profile_ids,
        worker_id="scheduler-2",
        modes=(AdultMessageScheduleMode.SHADOW,),
        lease_seconds=60,
        max_attempts=3,
        now=datetime(2026, 2, 2, 12, 0, 2, tzinfo=UTC),
    )
    assert retry.id == run_id
    assert retry.attempts == 2


@pytest.mark.asyncio
async def test_shadow_ready_is_terminal_and_never_creates_evaluation(db_session):
    profile, _, _ = await add_ready_window(db_session)
    analytics = ControlledAnalytics()
    service = scheduler_service(db_session, analytics, profile)
    run = await discover_and_claim(
        db_session,
        service,
        mode=AdultMessageScheduleMode.SHADOW,
        now=datetime(2026, 2, 2, 12, tzinfo=UTC),
    )
    run_id = run.id

    await service.process(
        run_id,
        worker_id="scheduler-1",
        now=datetime(2026, 2, 2, 12, tzinfo=UTC),
    )
    result = await AdultMessageSchedulerRepository(db_session).get(run_id)

    assert result.status == AdultMessageScheduleStatus.READY
    assert result.diagnostic["evaluation_ready"] is True
    assert result.retryable is False
    assert result.evaluation_job_id is None
    assert analytics.calls == []


@pytest.mark.asyncio
async def test_real_mode_creates_once_and_records_active(db_session):
    profile, _, _ = await add_ready_window(db_session)
    analytics = ControlledAnalytics()
    service = scheduler_service(db_session, analytics, profile)
    now = datetime(2026, 2, 2, 12, tzinfo=UTC)
    first = await discover_and_claim(
        db_session,
        service,
        mode=AdultMessageScheduleMode.REAL,
        now=now,
    )
    first_id = first.id
    await service.process(first_id, worker_id="scheduler-1", now=now)

    await service.discover(modes=(AdultMessageScheduleMode.REAL,), now=now)
    second = await AdultMessageSchedulerRepository(db_session).claim_next(
        allowed_profile_ids=service.allowed_profile_ids,
        worker_id="scheduler-2",
        modes=(AdultMessageScheduleMode.REAL,),
        lease_seconds=60,
        max_attempts=3,
        now=now,
    )
    result = await AdultMessageSchedulerRepository(db_session).get(first_id)

    assert result.status == AdultMessageScheduleStatus.COMPLETED
    assert result.evaluation_job_id is not None
    assert second is None
    assert len(analytics.calls) == 1
    assert await db_session.scalar(
        select(func.count(AdultMessageScheduleRun.id))
    ) == 1
    assert await db_session.scalar(
        select(func.count(AdultMessageEvaluationJob.id))
    ) == 1


@pytest.mark.asyncio
async def test_expired_scheduler_lease_is_recovered_after_restart(db_session):
    profile, _, _ = await add_ready_window(db_session)
    service = scheduler_service(db_session, ControlledAnalytics(), profile)
    started = datetime(2026, 2, 2, 12, tzinfo=UTC)
    abandoned = await discover_and_claim(
        db_session,
        service,
        mode=AdultMessageScheduleMode.SHADOW,
        worker_id="dead-worker",
        now=started,
    )

    recovered = await AdultMessageSchedulerRepository(db_session).claim_next(
        allowed_profile_ids=service.allowed_profile_ids,
        worker_id="replacement-worker",
        modes=(AdultMessageScheduleMode.SHADOW,),
        lease_seconds=60,
        max_attempts=3,
        now=started + timedelta(seconds=61),
    )
    await service.process(
        recovered.id,
        worker_id="replacement-worker",
        now=started + timedelta(seconds=61),
    )
    result = await AdultMessageSchedulerRepository(db_session).get(recovered.id)

    assert recovered.id == abandoned.id
    assert result.attempts == 2
    assert result.status == AdultMessageScheduleStatus.READY


@pytest.mark.asyncio
async def test_concurrent_instances_claim_same_window_only_once(
    db_session, db_session_factory
):
    profile, _, _ = await add_ready_window(db_session)
    service = scheduler_service(db_session, ControlledAnalytics(), profile)
    now = datetime(2026, 2, 2, 12, tzinfo=UTC)
    await service.discover(modes=(AdultMessageScheduleMode.REAL,), now=now)

    async def claim(worker_id):
        async with db_session_factory() as db:
            return await AdultMessageSchedulerRepository(db).claim_next(
                allowed_profile_ids=service.allowed_profile_ids,
                worker_id=worker_id,
                modes=(AdultMessageScheduleMode.REAL,),
                lease_seconds=60,
                max_attempts=3,
                now=now,
            )

    claims = await asyncio.gather(claim("worker-a"), claim("worker-b"))

    assert sum(item is not None for item in claims) == 1


@pytest.mark.asyncio
async def test_sending_evaluation_is_never_blindly_retried(db_session):
    profile, _, _ = await add_ready_window(db_session)
    analytics = ControlledAnalytics()
    service = scheduler_service(db_session, analytics, profile)
    now = datetime(2026, 2, 2, 12, tzinfo=UTC)
    await service.discover(modes=(AdultMessageScheduleMode.REAL,), now=now)
    diagnostic = await service.window_service.diagnose(
        profile_id=profile.id,
        evaluation_date=EVALUATION_DATE,
    )
    produced = await service.producer.produce_diagnostic(diagnostic)
    produced.job.status = AdultMessageEvaluationJobStatus.SENDING
    produced.job.attempts = 1
    await db_session.commit()
    run = await AdultMessageSchedulerRepository(db_session).claim_next(
        allowed_profile_ids=service.allowed_profile_ids,
        worker_id="scheduler-1",
        modes=(AdultMessageScheduleMode.REAL,),
        lease_seconds=60,
        max_attempts=3,
        now=now,
    )
    run_id = run.id

    await service.process(run_id, worker_id="scheduler-1", now=now)
    result = await AdultMessageSchedulerRepository(db_session).get(run_id)

    assert result.status == AdultMessageScheduleStatus.MANUAL_REVIEW
    assert result.last_error_code == "adult_message_result_uncertain"
    assert analytics.calls == []


@pytest.mark.asyncio
async def test_retryable_transport_error_recovers_same_frozen_job(db_session):
    profile, _, _ = await add_ready_window(db_session)
    analytics = ControlledAnalytics()
    service = scheduler_service(db_session, analytics, profile)
    now = datetime(2026, 2, 2, 12, tzinfo=UTC)
    await service.discover(modes=(AdultMessageScheduleMode.REAL,), now=now)
    diagnostic = await service.window_service.diagnose(
        profile_id=profile.id,
        evaluation_date=EVALUATION_DATE,
    )
    produced = await service.producer.produce_diagnostic(diagnostic)
    evaluation_job_id = produced.job.id
    analytics.http_failures[produced.job.request_id] = [503, None]
    repository = AdultMessageSchedulerRepository(db_session)
    first = await repository.claim_next(
        allowed_profile_ids=service.allowed_profile_ids,
        worker_id="scheduler-1",
        modes=(AdultMessageScheduleMode.REAL,),
        lease_seconds=60,
        max_attempts=3,
        now=now,
    )
    first_id = first.id

    await service.process(first_id, worker_id="scheduler-1", now=now)
    failed = await repository.get(first_id)
    assert failed.status == AdultMessageScheduleStatus.TECHNICAL_ERROR
    assert failed.retryable is True

    retry = await repository.claim_next(
        allowed_profile_ids=service.allowed_profile_ids,
        worker_id="scheduler-2",
        modes=(AdultMessageScheduleMode.REAL,),
        lease_seconds=60,
        max_attempts=3,
        now=now + timedelta(seconds=2),
    )
    await service.process(
        retry.id,
        worker_id="scheduler-2",
        now=now + timedelta(seconds=2),
    )
    completed = await repository.get(first_id)

    assert completed.status == AdultMessageScheduleStatus.COMPLETED
    assert completed.evaluation_job_id == evaluation_job_id
    assert len(analytics.calls) == 2
    assert analytics.calls[0] == analytics.calls[1]


@pytest.mark.asyncio
@pytest.mark.skipif(
    os.getenv("RUN_REAL_ADULT_MESSAGES_POSTGRES_TESTS") != "1",
    reason="requires isolated local PostgreSQL and Analytics instances",
)
async def test_scheduler_with_postgres_real_quality_and_isolated_analytics():
    engine = create_async_engine(os.environ["REAL_ADULT_MESSAGES_POSTGRES_URL"])
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with sessions() as db:
            profile, device, adult = await _profile_device_adult(db)
            await _add_verified_window(
                db,
                profile,
                device,
                recent_minutes=120,
            )
            await _add_historical_prerequisites(db, profile, device, adult)
            client = AdultMessagesClient(
                os.environ["REAL_ADULT_MESSAGES_ANALYTICS_URL"],
                os.environ["REAL_ADULT_MESSAGES_ANALYTICS_TOKEN"],
                5.0,
            )
            service = AdultMessageWeeklySchedulerService(
                db,
                client,
                recovery_days=0,
                blocked_retry_seconds=1,
                technical_retry_seconds=1,
                max_attempts=3,
                allowed_profile_ids=frozenset({profile.id}),
            )
            run = await discover_and_claim(
                db,
                service,
                mode=AdultMessageScheduleMode.REAL,
                now=datetime(2026, 2, 2, 12, tzinfo=UTC),
            )
            run_id = run.id

            await service.process(
                run_id,
                worker_id="scheduler-1",
                now=datetime(2026, 2, 2, 12, tzinfo=UTC),
            )
            result = await AdultMessageSchedulerRepository(db).get(run_id)
            history = await client.history(profile.id)

            assert result.status == AdultMessageScheduleStatus.COMPLETED
            assert len(history.versions) == 1
            assert history.versions[0].card.status == "ACTIVE"
    finally:
        await engine.dispose()


def test_worker_modes_follow_independent_flags():
    common = dict(
        analytics_service_url="http://analytics.test",
        analytics_service_token=TOKEN,
        analytics_timeout_seconds=1.0,
        poll_seconds=60,
        lease_seconds=60,
        recovery_days=6,
        blocked_retry_seconds=60,
        technical_retry_seconds=60,
        max_attempts=3,
        allowed_profile_ids=frozenset({uuid.uuid4()}),
    )
    shadow = AdultMessageWeeklySchedulerWorker(
        None,
        shadow_enabled=True,
        real_enabled=False,
        **common,
    )
    real = AdultMessageWeeklySchedulerWorker(
        None,
        shadow_enabled=False,
        real_enabled=True,
        **common,
    )
    both = AdultMessageWeeklySchedulerWorker(
        None,
        shadow_enabled=True,
        real_enabled=True,
        **common,
    )

    assert shadow.modes == (AdultMessageScheduleMode.SHADOW,)
    assert real.modes == (AdultMessageScheduleMode.REAL,)
    assert both.modes == (
        AdultMessageScheduleMode.SHADOW,
        AdultMessageScheduleMode.REAL,
    )

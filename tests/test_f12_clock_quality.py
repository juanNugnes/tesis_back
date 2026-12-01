from datetime import timedelta, timezone
import copy

import pytest

from app.repositories.f12_preparation_repository import F12PreparationRepository
from app.services.f12_operational_quality import (
    F12_OPERATIONAL_QUALITY_POLICY_VERSION,
    F12OperationalQualityPolicy,
)
from app.services.f12_preparation_service import F12PreparationService
from app.services.adult_message_window_service import AdultMessageWindowService
from test_f12_operational_quality import quality_fixture, assess
from test_adult_message_weekly_producer import _profile_device_adult


@pytest.mark.parametrize(
    ("difference", "verified"),
    [
        (timedelta(microseconds=-1), True),
        (timedelta(0), True),
        (timedelta(microseconds=1), False),
        (timedelta(minutes=19), False),
    ],
)
def test_source_cannot_be_after_receipt(difference, verified):
    capture, prepared = quality_fixture()
    capture.received_at = capture.source_created_at - difference
    result = assess(capture, prepared)
    assert result.quality_verified is verified
    assert result.checks["source_clock_consistent"] is verified
    if not verified:
        assert "SOURCE_CLOCK_AFTER_RECEIPT" in result.reason_codes


def test_delayed_upload_and_offset_equivalence_remain_valid():
    capture, prepared = quality_fixture()
    capture.received_at = capture.source_created_at.astimezone(
        timezone(timedelta(hours=-3))
    )
    assert assess(capture, prepared).quality_verified
    capture.received_at += timedelta(days=20)
    assert assess(capture, prepared).quality_verified


def test_legacy_audit_is_accepted_only_with_consistent_persisted_clocks():
    from types import SimpleNamespace
    import uuid
    from datetime import UTC, datetime

    capture, prepared = quality_fixture()
    preparation_id = uuid.uuid4()
    raw = assess(capture, prepared).audit_payload(
        evidence=capture, preparation_id=preparation_id, evaluated_at=datetime.now(UTC)
    )
    raw["policy_version"] = "f12-operational-quality-v1"
    raw["checks"].pop("source_clock_consistent")
    stored = SimpleNamespace(id=preparation_id, audit={"operational_quality": raw})
    assert AdultMessageWindowService._quality_decision(capture, stored)[0]
    capture.received_at = capture.source_created_at - timedelta(seconds=1)
    raw["received_at"] = capture.received_at.isoformat()
    result = AdultMessageWindowService._quality_decision(capture, stored)
    assert result[0] is False
    assert result[2] == ["SOURCE_CLOCK_AFTER_RECEIPT"]


@pytest.mark.asyncio
async def test_old_quality_audit_rechecked_without_changing_submission(db_session):
    profile, device, _ = await _profile_device_adult(db_session)
    capture, _ = quality_fixture()
    capture.profile_id, capture.device_id = profile.id, device.id
    from app.services.f12_evidence_validator import expected_capture_id

    capture.capture_id = expected_capture_id(
        profile.id, device.id, capture.local_date, 1, capture.content_sha256
    )
    # Store a valid original envelope whose source clock is ahead of receipt.
    capture.received_at = capture.source_created_at - timedelta(seconds=1)
    db_session.add(capture)
    await db_session.commit()
    service = F12PreparationService(F12PreparationRepository(db_session))
    prep = await service.prepare(
        evidence_id=capture.id, profile_id=profile.id, device_id=device.id
    )
    body, request_id, prep_id = (
        copy.deepcopy(prep.submission_body),
        prep.request_id,
        prep.id,
    )
    old = copy.deepcopy(prep.audit)
    old["operational_quality"]["policy_version"] = "f12-operational-quality-v1"
    old["operational_quality"]["quality_verified"] = True
    old["operational_quality"]["reason_codes"] = ["QUALITY_VERIFIED"]
    old["operational_quality"]["checks"].pop("source_clock_consistent")
    prep.audit = old
    await db_session.commit()
    assert not AdultMessageWindowService._quality_decision(capture, prep)[0]
    refreshed = await service.prepare(
        evidence_id=capture.id, profile_id=profile.id, device_id=device.id
    )
    assert (refreshed.id, refreshed.request_id, refreshed.submission_body) == (
        prep_id,
        request_id,
        body,
    )
    quality = refreshed.audit["operational_quality"]
    assert (
        refreshed.audit["operational_quality_history"][-1] == old["operational_quality"]
    )
    assert quality["policy_version"] == F12_OPERATIONAL_QUALITY_POLICY_VERSION
    assert quality["quality_verified"] is False
    assert "SOURCE_CLOCK_AFTER_RECEIPT" in quality["reason_codes"]
    assert (
        "SOURCE_CLOCK_AFTER_RECEIPT"
        in AdultMessageWindowService._quality_decision(capture, refreshed)[2]
    )

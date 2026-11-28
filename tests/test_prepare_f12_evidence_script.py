import argparse
import json
import uuid
from datetime import date
from types import SimpleNamespace

import pytest

from scripts import prepare_f12_evidence as command


def _settings(
    *,
    environment="development",
    database_url="postgresql+asyncpg://postgres:postgres@db:5432/tesis",
    analytics_service_url="http://analytics:8765",
):
    return SimpleNamespace(
        environment=environment,
        database_url=database_url,
        analytics_service_url=analytics_service_url,
    )


def test_guard_requires_development():
    with pytest.raises(SystemExit, match="only in development"):
        command.validate_local_development(
            _settings(environment="production"),
            confirmed=True,
        )


def test_guard_requires_explicit_fictitious_data_confirmation():
    with pytest.raises(SystemExit, match="confirm-fictitious-data"):
        command.validate_local_development(_settings(), confirmed=False)


@pytest.mark.parametrize(
    ("database_url", "analytics_url"),
    [
        ("postgresql+asyncpg://postgres:postgres@remote-db:5432/tesis", "http://analytics:8765"),
        ("postgresql+asyncpg://postgres:postgres@db:5432/tesis", "https://analytics.example"),
    ],
)
def test_guard_rejects_non_local_dependencies(database_url, analytics_url):
    with pytest.raises(SystemExit, match="Only local development"):
        command.validate_local_development(
            _settings(
                database_url=database_url,
                analytics_service_url=analytics_url,
            ),
            confirmed=True,
        )


def test_guard_accepts_local_development():
    command.validate_local_development(_settings(), confirmed=True)


def _evidence():
    return SimpleNamespace(
        id=uuid.UUID("11111111-1111-4111-8111-111111111111"),
        profile_id=uuid.UUID("22222222-2222-4222-8222-222222222222"),
        device_id=uuid.UUID("33333333-3333-4333-8333-333333333333"),
        capture_id="a" * 64,
        local_date=date(2026, 11, 17),
        time_zone="America/Argentina/Buenos_Aires",
    )


def _preparation():
    return SimpleNamespace(
        id=uuid.UUID("44444444-4444-4444-8444-444444444444"),
        request_id="f12prep-" + "a" * 64,
        preparer_commit="b" * 40,
        bridge_version="f12-backend-bridge-v1-candidate",
        tzdata_version="2026.5",
        projection_fingerprint="c" * 64,
        evidence_content_sha256="d" * 64,
        submission_body={
            "representation": {
                "representation_record_id": "record-1",
                "representation_spec_id": "daily_use_duration_minutes_v2",
                "interval_start": "2026-11-17T00:00:00-03:00",
                "interval_end": "2026-11-18T00:00:00-03:00",
                "value": 42.5,
                "unit": "minutes",
                "status": "OBSERVED",
                "coverage": {"value": None, "basis": "event boundaries"},
                "quality_flags": ["USER_ATTRIBUTION_UNVERIFIED"],
                "provenance": {
                    "source_id": "android-usage-events",
                    "source_version": "f12-android-export-adapter-v1-candidate",
                    "adapter_version": "v2",
                    "input_fingerprint": "e" * 64,
                },
            }
        },
    )


def test_summary_reports_value_status_timezone_tzdata_and_provenance():
    result = command.preparation_summary(_preparation(), _evidence())

    assert result["local_date"] == "2026-11-17"
    assert result["time_zone"] == "America/Argentina/Buenos_Aires"
    assert result["representation"]["value"] == 42.5
    assert result["representation"]["status"] == "OBSERVED"
    assert result["representation"]["provenance"]["source_id"] == "android-usage-events"
    assert result["preparer"]["tzdata_version"] == "2026.5"


@pytest.mark.asyncio
async def test_run_prepares_existing_evidence_and_prints_safe_summary(monkeypatch, capsys):
    evidence = _evidence()
    preparation = _preparation()
    calls = []

    class FakeSession:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, *_):
            return False

    class FakeRepository:
        def __init__(self, database):
            self.database = database

        async def lock_evidence(self, evidence_id):
            calls.append(("lock", evidence_id))
            return evidence

    class FakeService:
        def __init__(self, repository):
            self.repository = repository

        async def prepare(self, **kwargs):
            calls.append(("prepare", kwargs))
            return preparation

    monkeypatch.setattr(command, "get_settings", lambda: _settings())
    monkeypatch.setattr(command, "SessionLocal", FakeSession)
    monkeypatch.setattr(command, "F12PreparationRepository", FakeRepository)
    monkeypatch.setattr(command, "F12PreparationService", FakeService)

    await command.run(
        argparse.Namespace(
            evidence_id=evidence.id,
            confirm_fictitious_data=True,
        )
    )

    result = json.loads(capsys.readouterr().out)
    assert result["evidence_id"] == str(evidence.id)
    assert calls == [
        ("lock", evidence.id),
        (
            "prepare",
            {
                "evidence_id": evidence.id,
                "profile_id": evidence.profile_id,
                "device_id": evidence.device_id,
            },
        ),
    ]


@pytest.mark.asyncio
async def test_run_rejects_unknown_evidence(monkeypatch):
    class FakeSession:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, *_):
            return False

    class FakeRepository:
        def __init__(self, database):
            pass

        async def lock_evidence(self, evidence_id):
            return None

    monkeypatch.setattr(command, "get_settings", lambda: _settings())
    monkeypatch.setattr(command, "SessionLocal", FakeSession)
    monkeypatch.setattr(command, "F12PreparationRepository", FakeRepository)

    with pytest.raises(SystemExit, match="receipt was not found"):
        await command.run(
            argparse.Namespace(
                evidence_id=uuid.uuid4(),
                confirm_fictitious_data=True,
            )
        )

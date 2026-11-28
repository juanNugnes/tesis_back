"""Development-only preparation of one stored fictitious F12 evidence receipt."""

import argparse
import asyncio
import json
import uuid
from urllib.parse import urlparse

from sqlalchemy.engine import make_url

from app.core.config import get_settings
from app.db.session import SessionLocal
from app.repositories.f12_preparation_repository import F12PreparationRepository
from app.services.f12_preparation_service import (
    F12PreparationAccessDeniedError,
    F12PreparationContractError,
    F12PreparationIneligibleError,
    F12PreparationNotFoundError,
    F12PreparationPersistenceError,
    F12PreparationService,
)


_LOCAL_HOSTS = {"127.0.0.1", "localhost", "db", "analytics"}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "evidence_id",
        type=uuid.UUID,
        help="receipt_id returned by POST /f12-evidence/v1",
    )
    parser.add_argument(
        "--confirm-fictitious-data",
        action="store_true",
        help="Required acknowledgement that no real profile is being prepared",
    )
    return parser.parse_args()


def validate_local_development(settings, *, confirmed: bool) -> None:
    analytics_host = urlparse(settings.analytics_service_url).hostname
    database_host = make_url(settings.database_url).host
    if settings.environment != "development":
        raise SystemExit("This command is available only in development")
    if not confirmed:
        raise SystemExit("--confirm-fictitious-data is required")
    if analytics_host not in _LOCAL_HOSTS or database_host not in _LOCAL_HOSTS:
        raise SystemExit(
            "Only local development database and Analytics hosts are allowed"
        )


def preparation_summary(preparation, evidence) -> dict:
    representation = preparation.submission_body["representation"]
    provenance = representation["provenance"]
    return {
        "preparation_id": str(preparation.id),
        "evidence_id": str(evidence.id),
        "capture_id": evidence.capture_id,
        "request_id": preparation.request_id,
        "local_date": evidence.local_date.isoformat(),
        "time_zone": evidence.time_zone,
        "representation": {
            "representation_record_id": representation["representation_record_id"],
            "representation_spec_id": representation["representation_spec_id"],
            "interval_start": representation["interval_start"],
            "interval_end": representation["interval_end"],
            "value": representation["value"],
            "unit": representation["unit"],
            "status": representation["status"],
            "coverage": representation["coverage"],
            "quality_flags": representation["quality_flags"],
            "provenance": {
                "source_id": provenance["source_id"],
                "source_version": provenance["source_version"],
                "adapter_version": provenance["adapter_version"],
                "input_fingerprint": provenance["input_fingerprint"],
            },
        },
        "preparer": {
            "commit": preparation.preparer_commit,
            "bridge_version": preparation.bridge_version,
            "tzdata_version": preparation.tzdata_version,
            "projection_fingerprint": preparation.projection_fingerprint,
            "evidence_content_sha256": preparation.evidence_content_sha256,
        },
    }


async def run(args: argparse.Namespace) -> None:
    settings = get_settings()
    validate_local_development(
        settings,
        confirmed=args.confirm_fictitious_data,
    )

    async with SessionLocal() as db:
        repository = F12PreparationRepository(db)
        evidence = await repository.lock_evidence(args.evidence_id)
        if evidence is None:
            raise SystemExit("F12 evidence receipt was not found")
        try:
            preparation = await F12PreparationService(repository).prepare(
                evidence_id=evidence.id,
                profile_id=evidence.profile_id,
                device_id=evidence.device_id,
            )
        except F12PreparationIneligibleError as exc:
            raise SystemExit(f"{exc.code}: {exc}") from None
        except (
            F12PreparationNotFoundError,
            F12PreparationAccessDeniedError,
            F12PreparationContractError,
            F12PreparationPersistenceError,
        ) as exc:
            raise SystemExit(str(exc) or exc.__class__.__name__) from None

        print(json.dumps(preparation_summary(preparation, evidence), sort_keys=True))


if __name__ == "__main__":
    asyncio.run(run(parse_args()))

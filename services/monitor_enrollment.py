import secrets
from datetime import datetime, timezone
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from database.monitor_models import (
    MonitorAuditEvent,
    MonitorDeviceCredential,
    MonitorDeviceEnrollment,
)
from services.monitor_auth import DEVICE_WRITE_SCOPES, hash_token


def redeem_device_enrollment(
    db: Session,
    device_id: UUID,
    enrollment_code: str,
) -> str:
    now = datetime.now(timezone.utc)
    enrollment = db.scalar(
        select(MonitorDeviceEnrollment)
        .where(
            MonitorDeviceEnrollment.device_id == device_id,
            MonitorDeviceEnrollment.code_hash == hash_token(enrollment_code),
            MonitorDeviceEnrollment.consumed_at.is_(None),
            MonitorDeviceEnrollment.expires_at > now,
        )
        .with_for_update()
    )
    if enrollment is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Código de enrolamiento inválido o expirado",
        )

    existing_credentials = db.scalars(
        select(MonitorDeviceCredential)
        .where(
            MonitorDeviceCredential.device_id == device_id,
            MonitorDeviceCredential.is_active.is_(True),
        )
        .with_for_update()
    ).all()
    for credential in existing_credentials:
        credential.is_active = False
        credential.revoked_at = now

    device_token = secrets.token_urlsafe(32)
    enrollment.consumed_at = now
    db.add(
        MonitorDeviceCredential(
            device_id=device_id,
            key_hash=hash_token(device_token),
            scopes=sorted(DEVICE_WRITE_SCOPES),
        )
    )
    db.add(
        MonitorAuditEvent(
            actor_subject="device-enrollment",
            action="device_enrolled",
            target_type="device",
            target_id=str(device_id),
            details={},
        )
    )
    db.commit()
    return device_token

import secrets
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from database.monitor_models import (
    MonitorAuditEvent,
    MonitorDevice,
    MonitorDeviceCredential,
    MonitorDeviceEnrollment,
    MonitorUserCredential,
)
from services.monitor_auth import (
    DEVICE_SCOPES,
    MIN_TOKEN_LENGTH,
    USER_SCOPES,
    hash_token,
)


def _validate_token(token: str) -> None:
    if len(token) < MIN_TOKEN_LENGTH:
        raise ValueError(f"Credential must contain at least {MIN_TOKEN_LENGTH} characters")


def _audit(
    db: Session,
    actor_subject: str,
    action: str,
    target_type: str,
    target_id: str,
) -> None:
    if not actor_subject.strip() or len(actor_subject) > 255:
        raise ValueError("Invalid actor subject")
    db.add(
        MonitorAuditEvent(
            actor_subject=actor_subject,
            action=action,
            target_type=target_type,
            target_id=target_id,
            details={},
        )
    )


def provision_device(
    db: Session,
    device_id: UUID,
    token: str,
    actor_subject: str,
) -> UUID:
    _validate_token(token)
    if device_id.version != 4:
        raise ValueError("Device ID must be a UUID v4")
    device = db.get(MonitorDevice, device_id)
    if device is None:
        db.add(MonitorDevice(device_id=device_id))
    active = db.scalars(
        select(MonitorDeviceCredential).where(
            MonitorDeviceCredential.device_id == device_id,
            MonitorDeviceCredential.is_active.is_(True),
        )
    ).first()
    if active is not None:
        db.rollback()
        raise ValueError("Device already has an active credential")
    if db.scalar(
        select(MonitorDeviceCredential).where(
            MonitorDeviceCredential.key_hash == hash_token(token)
        )
    ) is not None or db.scalar(
        select(MonitorUserCredential).where(
            MonitorUserCredential.key_hash == hash_token(token)
        )
    ) is not None:
        db.rollback()
        raise ValueError("Credential is already in use")

    credential_id = uuid4()
    db.add(
        MonitorDeviceCredential(
            credential_id=credential_id,
            device_id=device_id,
            key_hash=hash_token(token),
            scopes=sorted(DEVICE_SCOPES),
        )
    )
    _audit(db, actor_subject, "device_provisioned", "device", str(device_id))
    db.commit()
    return credential_id


def issue_device_enrollment(
    db: Session,
    device_id: UUID,
    actor_subject: str,
    expires_in_minutes: int = 20,
    replace_active: bool = False,
) -> str:
    if device_id.version != 4:
        raise ValueError("Device ID must be a UUID v4")
    if not 1 <= expires_in_minutes <= 60:
        raise ValueError("Enrollment expiry must be between 1 and 60 minutes")

    device = db.scalar(
        select(MonitorDevice)
        .where(MonitorDevice.device_id == device_id)
        .with_for_update()
    )
    if device is None:
        db.add(MonitorDevice(device_id=device_id))
        db.flush()

    now = datetime.now(timezone.utc)
    if replace_active:
        active_credentials = db.scalars(
            select(MonitorDeviceCredential)
            .where(
                MonitorDeviceCredential.device_id == device_id,
                MonitorDeviceCredential.is_active.is_(True),
            )
            .with_for_update()
        ).all()
        for credential in active_credentials:
            credential.is_active = False
            credential.revoked_at = now

    previous_enrollments = db.scalars(
        select(MonitorDeviceEnrollment)
        .where(
            MonitorDeviceEnrollment.device_id == device_id,
            MonitorDeviceEnrollment.consumed_at.is_(None),
            MonitorDeviceEnrollment.expires_at > now,
        )
        .with_for_update()
    ).all()
    for enrollment in previous_enrollments:
        enrollment.expires_at = now

    enrollment_code = secrets.token_urlsafe(32)
    db.add(
        MonitorDeviceEnrollment(
            device_id=device_id,
            code_hash=hash_token(enrollment_code),
            created_by=actor_subject,
            expires_at=now + timedelta(minutes=expires_in_minutes),
        )
    )
    _audit(
        db,
        actor_subject,
        "device_enrollment_issued",
        "device",
        str(device_id),
    )
    if replace_active:
        _audit(
            db,
            actor_subject,
            "device_credentials_revoked_for_reenrollment",
            "device",
            str(device_id),
        )
    db.commit()
    return enrollment_code


def rotate_device_credential(
    db: Session,
    device_id: UUID,
    new_token: str,
    actor_subject: str,
) -> UUID:
    _validate_token(new_token)
    device = db.get(MonitorDevice, device_id)
    if device is None:
        raise ValueError("Device is not provisioned")
    if db.scalar(
        select(MonitorDeviceCredential).where(
            MonitorDeviceCredential.key_hash == hash_token(new_token)
        )
    ) is not None or db.scalar(
        select(MonitorUserCredential).where(
            MonitorUserCredential.key_hash == hash_token(new_token)
        )
    ) is not None:
        raise ValueError("Credential is already in use")

    now = datetime.now(timezone.utc)
    active_credentials = db.scalars(
        select(MonitorDeviceCredential).where(
            MonitorDeviceCredential.device_id == device_id,
            MonitorDeviceCredential.is_active.is_(True),
        )
    ).all()
    for credential in active_credentials:
        credential.is_active = False
        credential.revoked_at = now

    credential_id = uuid4()
    db.add(
        MonitorDeviceCredential(
            credential_id=credential_id,
            device_id=device_id,
            key_hash=hash_token(new_token),
            scopes=sorted(DEVICE_SCOPES),
        )
    )
    _audit(db, actor_subject, "device_credential_rotated", "device", str(device_id))
    db.commit()
    return credential_id


def revoke_device_credential(
    db: Session,
    credential_id: UUID,
    actor_subject: str,
) -> None:
    credential = db.get(MonitorDeviceCredential, credential_id)
    if credential is None or not credential.is_active:
        raise ValueError("Active device credential not found")
    credential.is_active = False
    credential.revoked_at = datetime.now(timezone.utc)
    _audit(
        db,
        actor_subject,
        "device_credential_revoked",
        "device_credential",
        str(credential_id),
    )
    db.commit()


def provision_user(
    db: Session,
    subject: str,
    token: str,
    scopes: list[str],
    actor_subject: str,
) -> UUID:
    _validate_token(token)
    unknown_scopes = set(scopes) - USER_SCOPES
    if unknown_scopes:
        raise ValueError("Unsupported user credential scope")
    if not subject.strip() or len(subject) > 255:
        raise ValueError("Invalid user subject")
    if db.scalar(
        select(MonitorUserCredential).where(
            MonitorUserCredential.key_hash == hash_token(token)
        )
    ) is not None or db.scalar(
        select(MonitorDeviceCredential).where(
            MonitorDeviceCredential.key_hash == hash_token(token)
        )
    ) is not None:
        raise ValueError("Credential is already in use")

    credential_id = uuid4()
    db.add(
        MonitorUserCredential(
            credential_id=credential_id,
            subject=subject,
            key_hash=hash_token(token),
            scopes=sorted(set(scopes)),
        )
    )
    _audit(
        db,
        actor_subject,
        "user_credential_provisioned",
        "user_credential",
        str(credential_id),
    )
    db.commit()
    return credential_id


def revoke_user_credential(
    db: Session,
    credential_id: UUID,
    actor_subject: str,
) -> None:
    credential = db.get(MonitorUserCredential, credential_id)
    if credential is None or not credential.is_active:
        raise ValueError("Active user credential not found")
    credential.is_active = False
    credential.revoked_at = datetime.now(timezone.utc)
    _audit(
        db,
        actor_subject,
        "user_credential_revoked",
        "user_credential",
        str(credential_id),
    )
    db.commit()


def rotate_user_credential(
    db: Session,
    credential_id: UUID,
    new_token: str,
    actor_subject: str,
) -> UUID:
    _validate_token(new_token)
    credential = db.get(MonitorUserCredential, credential_id)
    if credential is None or not credential.is_active:
        raise ValueError("Active user credential not found")
    if db.scalar(
        select(MonitorUserCredential).where(
            MonitorUserCredential.key_hash == hash_token(new_token)
        )
    ) is not None or db.scalar(
        select(MonitorDeviceCredential).where(
            MonitorDeviceCredential.key_hash == hash_token(new_token)
        )
    ) is not None:
        raise ValueError("Credential is already in use")

    subject = credential.subject
    scopes = list(credential.scopes)
    now = datetime.now(timezone.utc)
    credential.is_active = False
    credential.revoked_at = now
    new_credential_id = uuid4()
    db.add(
        MonitorUserCredential(
            credential_id=new_credential_id,
            subject=subject,
            key_hash=hash_token(new_token),
            scopes=scopes,
        )
    )
    _audit(
        db,
        actor_subject,
        "user_credential_rotated",
        "user_credential",
        str(credential_id),
    )
    db.commit()
    return new_credential_id

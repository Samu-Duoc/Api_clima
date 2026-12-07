import hashlib
import hmac
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from database.monitor_models import MonitorDeviceCredential, MonitorUserCredential


DEVICE_WRITE_SCOPES = frozenset(
    {
        "monitor:heartbeat:write",
        "monitor:incidents:write",
    }
)
DEVICE_SCOPES = DEVICE_WRITE_SCOPES | {"monitor:tests:write"}
USER_SCOPES = frozenset(
    {
        "monitor:read",
        "monitor:identity:read",
    }
)
MIN_TOKEN_LENGTH = 32


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def require_device_credential(
    db: Session,
    device_id: UUID,
    token: str | None,
    required_scope: str,
) -> MonitorDeviceCredential:
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Credenciales de dispositivo no válidas",
        )

    presented_hash = hash_token(token)
    credentials = db.scalars(
        select(MonitorDeviceCredential).where(
            MonitorDeviceCredential.device_id == device_id,
            MonitorDeviceCredential.is_active.is_(True),
        )
    ).all()
    matched = None
    for credential in credentials:
        if hmac.compare_digest(credential.key_hash, presented_hash):
            matched = credential

    if matched is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Credenciales de dispositivo no válidas",
        )
    if required_scope not in matched.scopes:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Permiso insuficiente",
        )
    return matched


def require_user_credential(
    db: Session,
    token: str | None,
    required_scope: str,
) -> MonitorUserCredential:
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Credenciales de usuario no válidas",
        )

    presented_hash = hash_token(token)
    credential = db.scalar(
        select(MonitorUserCredential).where(
            MonitorUserCredential.key_hash == presented_hash,
            MonitorUserCredential.is_active.is_(True),
        )
    )
    if credential is None or not hmac.compare_digest(
        credential.key_hash, presented_hash
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Credenciales de usuario no válidas",
        )
    if required_scope not in credential.scopes:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Permiso insuficiente",
        )
    return credential

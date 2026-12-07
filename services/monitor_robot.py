import base64
import binascii
import hashlib
import json
from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import case, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from database.monitor_models import (
    MonitorDevice,
    MonitorIncident,
    MonitorMetricSample,
    MonitorStabilityTest,
)
from database.models import EjecucionRobot
from routers.monitor_schemas import (
    DeviceOutput,
    HeartbeatInput,
    HeartbeatOutput,
    IncidentInput,
    IncidentOutput,
    MetricSampleOutput,
    MonitorPublicSummaryOutput,
    StabilityTestInput,
    StabilityTestOutput,
)

ONLINE_WINDOW = timedelta(seconds=120)
PUBLIC_SUMMARY_MIN_DEVICE_COUNT = 5


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def connection_status(
    last_seen_at: datetime | None,
    now: datetime | None = None,
) -> str:
    if last_seen_at is None:
        return "never_seen"
    current_time = _as_utc(now or utc_now())
    return (
        "online"
        if _as_utc(last_seen_at) >= current_time - ONLINE_WINDOW
        else "disconnected"
    )


def get_public_summary(db: Session) -> MonitorPublicSummaryOutput:
    cutoff = utc_now() - ONLINE_WINDOW
    row = db.execute(
        select(
            func.count(MonitorDevice.device_id).label("total_devices"),
            func.sum(
                case((MonitorDevice.last_seen_at >= cutoff, 1), else_=0)
            ).label("online_devices"),
            func.sum(
                case((MonitorDevice.last_seen_at < cutoff, 1), else_=0)
            ).label("disconnected_devices"),
            func.sum(
                case((MonitorDevice.last_seen_at.is_(None), 1), else_=0)
            ).label("never_seen_devices"),
            func.count(MonitorDevice.cpu_percent).label("cpu_value_count"),
            func.avg(MonitorDevice.cpu_percent).label("average_cpu_percent"),
            func.count(MonitorDevice.memory_percent).label("memory_value_count"),
            func.avg(MonitorDevice.memory_percent).label("average_memory_percent"),
        )
    ).one()
    total_devices = int(row.total_devices or 0)
    if total_devices < PUBLIC_SUMMARY_MIN_DEVICE_COUNT:
        return MonitorPublicSummaryOutput(
            available=False,
            total_devices=None,
            online_devices=None,
            disconnected_devices=None,
            never_seen_devices=None,
            average_cpu_percent=None,
            average_memory_percent=None,
            total_executions=None,
            completed_executions=None,
            failed_executions=None,
        )

    execution_row = db.execute(
        select(
            func.count(EjecucionRobot.id).label("total_executions"),
            func.sum(
                case(
                    (EjecucionRobot.estado.ilike("%completada%"), 1),
                    else_=0,
                )
            ).label("completed_executions"),
            func.sum(
                case(
                    (EjecucionRobot.estado.ilike("%fallida%"), 1),
                    else_=0,
                )
            ).label("failed_executions"),
        )
    ).one()

    return MonitorPublicSummaryOutput(
        available=True,
        total_devices=total_devices,
        online_devices=int(row.online_devices or 0),
        disconnected_devices=int(row.disconnected_devices or 0),
        never_seen_devices=int(row.never_seen_devices or 0),
        average_cpu_percent=(
            round(float(row.average_cpu_percent), 1)
            if row.cpu_value_count >= PUBLIC_SUMMARY_MIN_DEVICE_COUNT
            and row.average_cpu_percent is not None
            else None
        ),
        average_memory_percent=(
            round(float(row.average_memory_percent), 1)
            if row.memory_value_count >= PUBLIC_SUMMARY_MIN_DEVICE_COUNT
            and row.average_memory_percent is not None
            else None
        ),
        total_executions=int(execution_row.total_executions or 0),
        completed_executions=int(execution_row.completed_executions or 0),
        failed_executions=int(execution_row.failed_executions or 0),
    )


def _device_output(device: MonitorDevice, now: datetime) -> DeviceOutput:
    operating_system = None
    if device.os_name is not None:
        operating_system = {
            "name": device.os_name,
            "version": device.os_version or "",
            "architecture": device.os_architecture or "",
        }
    return DeviceOutput(
        device_id=device.device_id,
        hostname=device.hostname,
        operating_system=operating_system,
        agent_version=device.agent_version,
        provisioned_at=_as_utc(device.provisioned_at),
        registered_at=(
            _as_utc(device.registered_at) if device.registered_at else None
        ),
        last_seen_at=_as_utc(device.last_seen_at) if device.last_seen_at else None,
        connection_status=connection_status(device.last_seen_at, now),
        agent_status=device.agent_status,
        rocketbot_status=device.rocketbot_status,
        cpu_percent=device.cpu_percent,
        memory_percent=device.memory_percent,
    )


def _request_digest(payload: HeartbeatInput | IncidentInput | StabilityTestInput) -> str:
    canonical = json.dumps(
        payload.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _encode_cursor(snapshot: datetime, after_device_id: UUID) -> str:
    payload = {
        "v": 1,
        "snapshot": _as_utc(snapshot).isoformat(),
        "after": str(after_device_id),
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_cursor(cursor: str) -> tuple[datetime, UUID]:
    try:
        if len(cursor) > 512:
            raise ValueError
        padded = cursor + "=" * (-len(cursor) % 4)
        payload = json.loads(base64.b64decode(padded, altchars=b"-_", validate=True))
        if not isinstance(payload, dict) or payload.get("v") != 1:
            raise ValueError
        snapshot = datetime.fromisoformat(payload["snapshot"])
        if snapshot.tzinfo is None or snapshot.utcoffset() is None:
            raise ValueError
        return snapshot.astimezone(timezone.utc), UUID(payload["after"])
    except (binascii.Error, KeyError, TypeError, ValueError, json.JSONDecodeError):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cursor inválido",
        ) from None


def list_devices(
    db: Session,
    limit: int,
    cursor: str | None,
) -> tuple[list[DeviceOutput], str | None, datetime]:
    now = utc_now()
    if cursor:
        snapshot, after_device_id = _decode_cursor(cursor)
    else:
        snapshot = now
        after_device_id = None

    statement = select(MonitorDevice).where(
        MonitorDevice.provisioned_at <= snapshot
    )
    if after_device_id is not None:
        statement = statement.where(MonitorDevice.device_id > after_device_id)
    statement = statement.order_by(MonitorDevice.device_id).limit(limit + 1)
    rows = list(db.scalars(statement).all())
    has_more = len(rows) > limit
    rows = rows[:limit]
    next_cursor = (
        _encode_cursor(snapshot, rows[-1].device_id)
        if has_more and rows
        else None
    )
    return [_device_output(row, now) for row in rows], next_cursor, snapshot


def get_device(db: Session, device_id: UUID) -> DeviceOutput:
    device = db.get(MonitorDevice, device_id)
    if device is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Equipo no encontrado",
        )
    return _device_output(device, utc_now())


def record_heartbeat(
    db: Session,
    payload: HeartbeatInput,
    allow_unregistered: bool = False,
) -> HeartbeatOutput:
    received_at = utc_now()
    device = db.get(MonitorDevice, payload.device_id)
    if device is None:
        if not allow_unregistered:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Credenciales de dispositivo no válidas",
            )
        device = MonitorDevice(
            device_id=payload.device_id,
            provisioned_at=received_at,
        )
        db.add(device)

    device.hostname = payload.hostname
    device.os_name = payload.operating_system.name
    device.os_version = payload.operating_system.version
    device.os_architecture = payload.operating_system.architecture
    device.agent_version = payload.agent_version
    device.agent_status = payload.agent_status
    device.rocketbot_status = payload.rocketbot_status
    device.cpu_percent = payload.cpu_percent
    device.memory_percent = payload.memory_percent
    device.last_observed_at = payload.observed_at
    device.last_seen_at = received_at
    if device.registered_at is None:
        device.registered_at = received_at
    if payload.cpu_percent is not None or payload.memory_percent is not None:
        db.add(
            MonitorMetricSample(
                device_id=device.device_id,
                observed_at=payload.observed_at,
                received_at=received_at,
                cpu_percent=payload.cpu_percent,
                memory_percent=payload.memory_percent,
            )
        )

    db.commit()
    return HeartbeatOutput(
        device_id=device.device_id,
        connection_status=connection_status(device.last_seen_at, received_at),
        last_seen_at=received_at,
        received_at=received_at,
    )


def list_metric_samples(
    db: Session,
    device_id: UUID,
    limit: int,
) -> tuple[int, list[MetricSampleOutput]]:
    if db.get(MonitorDevice, device_id) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Equipo no encontrado",
        )
    total = db.scalar(
        select(func.count())
        .select_from(MonitorMetricSample)
        .where(MonitorMetricSample.device_id == device_id)
    ) or 0
    samples = db.scalars(
        select(MonitorMetricSample)
        .where(MonitorMetricSample.device_id == device_id)
        .order_by(
            MonitorMetricSample.received_at.desc(),
            MonitorMetricSample.sample_id.desc(),
        )
        .limit(limit)
    ).all()
    return total, [
        MetricSampleOutput(
            sample_id=sample.sample_id,
            device_id=sample.device_id,
            observed_at=_as_utc(sample.observed_at),
            received_at=_as_utc(sample.received_at),
            cpu_percent=sample.cpu_percent,
            memory_percent=sample.memory_percent,
        )
        for sample in samples
    ]


def _incident_output(
    incident: MonitorIncident,
    duplicate: bool = False,
) -> IncidentOutput:
    return IncidentOutput(
        incident_id=incident.incident_id,
        device_id=incident.device_id,
        category=incident.category,
        description=incident.description,
        occurred_at=_as_utc(incident.occurred_at),
        received_at=_as_utc(incident.received_at),
        status=incident.status,
        details=incident.details,
        duplicate=duplicate,
    )


def _raise_idempotency_conflict() -> None:
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail="El identificador ya existe con contenido diferente",
    )


def create_incident(
    db: Session,
    device_id: UUID,
    payload: IncidentInput,
) -> tuple[IncidentOutput, bool]:
    digest = _request_digest(payload)
    existing = db.scalar(
        select(MonitorIncident).where(
            MonitorIncident.device_id == device_id,
            MonitorIncident.incident_id == payload.incident_id,
        )
    )
    if existing is not None:
        if existing.request_digest != digest:
            _raise_idempotency_conflict()
        return _incident_output(existing, duplicate=True), False

    incident = MonitorIncident(
        incident_id=payload.incident_id,
        device_id=device_id,
        category=payload.category,
        description=payload.description,
        occurred_at=payload.occurred_at,
        received_at=utc_now(),
        status="open",
        details=payload.details,
        request_digest=digest,
    )
    db.add(incident)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.scalar(
            select(MonitorIncident).where(
                MonitorIncident.device_id == device_id,
                MonitorIncident.incident_id == payload.incident_id,
            )
        )
        if existing is not None:
            if existing.request_digest == digest:
                return _incident_output(existing, duplicate=True), False
            _raise_idempotency_conflict()
        raise
    db.refresh(incident)
    return _incident_output(incident), True


def list_incidents(
    db: Session,
    device_id: UUID,
    limit: int,
) -> list[IncidentOutput]:
    if db.get(MonitorDevice, device_id) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Equipo no encontrado",
        )
    incidents = db.scalars(
        select(MonitorIncident)
        .where(MonitorIncident.device_id == device_id)
        .order_by(MonitorIncident.occurred_at.desc(), MonitorIncident.incident_id)
        .limit(limit)
    ).all()
    return [_incident_output(incident) for incident in incidents]


def _stability_test_output(
    test: MonitorStabilityTest,
    duplicate: bool = False,
) -> StabilityTestOutput:
    return StabilityTestOutput(
        test_id=test.test_id,
        device_id=test.device_id,
        definition=test.definition,
        started_at=_as_utc(test.started_at),
        ended_at=_as_utc(test.ended_at),
        duration_seconds=test.duration_seconds,
        result=test.result,
        errors=test.errors,
        metrics=test.metrics,
        summary=test.summary,
        received_at=_as_utc(test.received_at),
        duplicate=duplicate,
    )


def create_stability_test(
    db: Session,
    device_id: UUID,
    payload: StabilityTestInput,
) -> tuple[StabilityTestOutput, bool]:
    digest = _request_digest(payload)
    existing = db.scalar(
        select(MonitorStabilityTest).where(
            MonitorStabilityTest.device_id == device_id,
            MonitorStabilityTest.test_id == payload.test_id,
        )
    )
    if existing is not None:
        if existing.request_digest != digest:
            _raise_idempotency_conflict()
        return _stability_test_output(existing, duplicate=True), False

    stability_test = MonitorStabilityTest(
        test_id=payload.test_id,
        device_id=device_id,
        definition=payload.definition,
        started_at=payload.started_at,
        ended_at=payload.ended_at,
        duration_seconds=(payload.ended_at - payload.started_at).total_seconds(),
        result=payload.result,
        errors=payload.errors,
        metrics=payload.metrics,
        summary=payload.summary,
        request_digest=digest,
        received_at=utc_now(),
    )
    db.add(stability_test)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.scalar(
            select(MonitorStabilityTest).where(
                MonitorStabilityTest.device_id == device_id,
                MonitorStabilityTest.test_id == payload.test_id,
            )
        )
        if existing is not None and existing.request_digest == digest:
            return _stability_test_output(existing, duplicate=True), False
        if existing is not None:
            _raise_idempotency_conflict()
        raise
    db.refresh(stability_test)
    return _stability_test_output(stability_test), True


def list_stability_tests(
    db: Session,
    device_id: UUID,
    limit: int,
) -> list[StabilityTestOutput]:
    if db.get(MonitorDevice, device_id) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Equipo no encontrado",
        )
    tests = db.scalars(
        select(MonitorStabilityTest)
        .where(MonitorStabilityTest.device_id == device_id)
        .order_by(MonitorStabilityTest.started_at.desc(), MonitorStabilityTest.test_id)
        .limit(limit)
    ).all()
    return [_stability_test_output(test) for test in tests]

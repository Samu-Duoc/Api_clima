import ipaddress
import logging
import os
from collections.abc import Callable
from typing import Annotated
from typing import TypeVar
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    Request,
    Response,
    Security,
    status,
)
from fastapi.security import APIKeyHeader
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from database.connection import get_db
from routers.monitor_schemas import (
    DeviceEnrollmentInput,
    DeviceEnrollmentOutput,
    DeviceOutput,
    DevicePage,
    HeartbeatInput,
    HeartbeatOutput,
    IncidentInput,
    IncidentOutput,
    IncidentPage,
    MetricSamplePage,
    MonitorPublicSummaryOutput,
    StabilityTestInput,
    StabilityTestOutput,
    StabilityTestPage,
)
from services.monitor_auth import (
    require_device_credential,
    require_user_credential,
)
from services.monitor_robot import (
    create_incident,
    create_stability_test,
    get_public_summary,
    get_device,
    list_devices,
    list_incidents,
    list_metric_samples,
    list_stability_tests,
    record_heartbeat,
)
from services.monitor_enrollment import redeem_device_enrollment


router = APIRouter(prefix="/api/monitor-robot/v1", tags=["Monitor Robot v1"])
logger = logging.getLogger("uvicorn.error")
Result = TypeVar("Result")
device_token_header = APIKeyHeader(
    name="X-Monitor-Device-Token",
    scheme_name="MonitorDeviceToken",
    auto_error=False,
)
user_token_header = APIKeyHeader(
    name="X-Monitor-User-Token",
    scheme_name="MonitorUserToken",
    auto_error=False,
)
DbSession = Annotated[Session, Depends(get_db)]
DeviceToken = Annotated[str | None, Security(device_token_header)]
UserToken = Annotated[str | None, Security(user_token_header)]


def _database_call(operation: Callable[[], Result]) -> Result:
    try:
        return operation()
    except SQLAlchemyError as error:
        logger.error(
            "Monitor persistence failed (error_type=%s)",
            type(error).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Monitor persistence temporarily unavailable",
        ) from None


def _require_known_device(db: Session, device_id: UUID, token: str | None, scope: str):
    return require_device_credential(db, device_id, token, scope)


def _require_dashboard_user(db: Session, token: str | None, scope: str):
    return require_user_credential(db, token, scope)


def _is_local_test_request(request: Request) -> bool:
    if os.getenv("MONITOR_LOCAL_TEST_MODE", "").strip() != "1":
        return False
    if request.client is None:
        return False

    try:
        client_is_loopback = ipaddress.ip_address(request.client.host).is_loopback
        hostname = request.url.hostname
        host_is_loopback = (
            hostname is not None and ipaddress.ip_address(hostname).is_loopback
        )
    except ValueError:
        return False
    return client_is_loopback and host_is_loopback


@router.get("/summary", response_model=MonitorPublicSummaryOutput)
def public_summary(db: DbSession) -> MonitorPublicSummaryOutput:
    return _database_call(lambda: get_public_summary(db))


@router.post(
    "/enroll",
    response_model=DeviceEnrollmentOutput,
    status_code=status.HTTP_201_CREATED,
)
def enroll_device(
    payload: DeviceEnrollmentInput,
    db: DbSession,
) -> DeviceEnrollmentOutput:
    def operation() -> DeviceEnrollmentOutput:
        device_token = redeem_device_enrollment(
            db,
            payload.device_id,
            payload.enrollment_code.get_secret_value(),
        )
        return DeviceEnrollmentOutput(
            device_id=payload.device_id,
            device_token=device_token,
        )

    return _database_call(operation)


@router.post("/heartbeat", response_model=HeartbeatOutput)
def heartbeat(
    payload: HeartbeatInput,
    db: DbSession,
    token: DeviceToken,
    request: Request,
) -> HeartbeatOutput:
    def operation() -> HeartbeatOutput:
        local_test_request = _is_local_test_request(request)
        if not local_test_request:
            _require_known_device(
                db,
                payload.device_id,
                token,
                "monitor:heartbeat:write",
            )
        return record_heartbeat(
            db,
            payload,
            allow_unregistered=local_test_request,
        )

    return _database_call(operation)


@router.get("/devices", response_model=DevicePage)
def devices(
    db: DbSession,
    token: UserToken,
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
    cursor: str | None = None,
) -> DevicePage:
    def operation() -> DevicePage:
        if not _is_local_test_request(request):
            _require_dashboard_user(db, token, "monitor:read")
        items, next_cursor, snapshot = list_devices(db, limit, cursor)
        return DevicePage(items=items, next_cursor=next_cursor, snapshot=snapshot)

    return _database_call(operation)


@router.get("/devices/{device_id}", response_model=DeviceOutput)
def device(
    device_id: UUID,
    db: DbSession,
    token: UserToken,
) -> DeviceOutput:
    def operation() -> DeviceOutput:
        _require_dashboard_user(db, token, "monitor:identity:read")
        return get_device(db, device_id)

    return _database_call(operation)


@router.get(
    "/devices/{device_id}/metrics",
    response_model=MetricSamplePage,
)
def device_metrics(
    device_id: UUID,
    db: DbSession,
    token: UserToken,
    request: Request,
    limit: int = Query(default=100, ge=1, le=500),
) -> MetricSamplePage:
    def operation() -> MetricSamplePage:
        if not _is_local_test_request(request):
            _require_dashboard_user(db, token, "monitor:read")
        total, items = list_metric_samples(db, device_id, limit)
        return MetricSamplePage(total=total, items=items)

    return _database_call(operation)


@router.post(
    "/incidents",
    response_model=IncidentOutput,
    status_code=status.HTTP_201_CREATED,
)
def create_device_incident(
    payload: IncidentInput,
    response: Response,
    db: DbSession,
    token: DeviceToken,
    request: Request,
) -> IncidentOutput:
    def operation() -> IncidentOutput:
        if not _is_local_test_request(request):
            _require_known_device(
                db,
                payload.device_id,
                token,
                "monitor:incidents:write",
            )
        incident, created = create_incident(db, payload.device_id, payload)
        if not created:
            response.status_code = status.HTTP_200_OK
        return incident

    return _database_call(operation)


@router.get(
    "/devices/{device_id}/incidents",
    response_model=IncidentPage,
)
def device_incidents(
    device_id: UUID,
    db: DbSession,
    token: UserToken,
    request: Request,
    limit: int = Query(default=100, ge=1, le=500),
) -> IncidentPage:
    def operation() -> IncidentPage:
        if not _is_local_test_request(request):
            _require_dashboard_user(db, token, "monitor:read")
        items = list_incidents(db, device_id, limit)
        return IncidentPage(total=len(items), items=items)

    return _database_call(operation)


@router.post(
    "/stability-tests",
    response_model=StabilityTestOutput,
    status_code=status.HTTP_201_CREATED,
)
def create_device_stability_test(
    payload: StabilityTestInput,
    response: Response,
    db: DbSession,
    token: DeviceToken,
) -> StabilityTestOutput:
    def operation() -> StabilityTestOutput:
        _require_known_device(db, payload.device_id, token, "monitor:tests:write")
        result, created = create_stability_test(db, payload.device_id, payload)
        if not created:
            response.status_code = status.HTTP_200_OK
        return result

    return _database_call(operation)


@router.get(
    "/devices/{device_id}/stability-tests",
    response_model=StabilityTestPage,
)
def device_stability_tests(
    device_id: UUID,
    db: DbSession,
    token: UserToken,
    limit: int = Query(default=100, ge=1, le=500),
) -> StabilityTestPage:
    def operation() -> StabilityTestPage:
        _require_dashboard_user(db, token, "monitor:read")
        items = list_stability_tests(db, device_id, limit)
        return StabilityTestPage(total=len(items), items=items)

    return _database_call(operation)

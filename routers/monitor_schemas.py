from datetime import datetime, timezone
from typing import Any, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    field_validator,
    model_validator,
)


class MonitorInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class OperatingSystem(MonitorInput):
    name: str = Field(min_length=1, max_length=100)
    version: str = Field(min_length=1, max_length=100)
    architecture: str = Field(min_length=1, max_length=100)


class HeartbeatInput(MonitorInput):
    device_id: UUID
    agent_version: str = Field(min_length=1, max_length=100)
    hostname: str = Field(min_length=1, max_length=255)
    operating_system: OperatingSystem
    agent_status: str = Field(min_length=1, max_length=50)
    rocketbot_status: str = Field(min_length=1, max_length=50)
    token_monitor_status: Literal["unknown"] = "unknown"
    cpu_percent: float | None = Field(default=None, ge=0, le=100)
    memory_percent: float | None = Field(default=None, ge=0, le=100)
    observed_at: datetime

    @field_validator("device_id")
    @classmethod
    def device_id_must_be_v4(cls, value: UUID) -> UUID:
        if value.version != 4:
            raise ValueError("device_id must be a UUID v4")
        return value

    @field_validator("observed_at")
    @classmethod
    def observed_at_must_be_timezone_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("observed_at must include a timezone")
        return value.astimezone(timezone.utc)


class DeviceEnrollmentInput(MonitorInput):
    device_id: UUID
    enrollment_code: SecretStr = Field(min_length=32, max_length=128)

    @field_validator("device_id")
    @classmethod
    def device_id_must_be_v4(cls, value: UUID) -> UUID:
        if value.version != 4:
            raise ValueError("device_id must be a UUID v4")
        return value


class DeviceEnrollmentOutput(BaseModel):
    device_id: UUID
    device_token: str


class HeartbeatOutput(BaseModel):
    device_id: UUID
    connection_status: Literal["online", "disconnected", "never_seen"]
    last_seen_at: datetime
    received_at: datetime
    token_monitor_status: Literal["unknown"] = "unknown"
    token_expires_at: None = None


class DeviceOutput(BaseModel):
    device_id: UUID
    hostname: str | None
    operating_system: OperatingSystem | None
    agent_version: str | None
    provisioned_at: datetime
    registered_at: datetime | None
    last_seen_at: datetime | None
    connection_status: Literal["online", "disconnected", "never_seen"]
    agent_status: str | None
    rocketbot_status: str | None
    token_monitor_status: Literal["unknown"] = "unknown"
    token_expires_at: None = None
    cpu_percent: float | None
    memory_percent: float | None


class DevicePage(BaseModel):
    items: list[DeviceOutput]
    next_cursor: str | None
    snapshot: datetime


class MonitorPublicSummaryOutput(BaseModel):
    available: bool
    total_devices: int | None
    online_devices: int | None
    disconnected_devices: int | None
    never_seen_devices: int | None
    average_cpu_percent: float | None
    average_memory_percent: float | None
    total_executions: int | None
    completed_executions: int | None
    failed_executions: int | None


class MetricSampleOutput(BaseModel):
    sample_id: UUID
    device_id: UUID
    observed_at: datetime
    received_at: datetime
    cpu_percent: float | None
    memory_percent: float | None


class MetricSamplePage(BaseModel):
    total: int
    items: list[MetricSampleOutput]


class IncidentInput(MonitorInput):
    device_id: UUID
    incident_id: UUID
    category: Literal[
        "backend_connection_lost",
        "backend_connection_recovered",
        "rocketbot_stopped",
        "rocketbot_recovered",
        "rocketbot_observation_error",
    ]
    description: str = Field(min_length=1, max_length=4000)
    occurred_at: datetime
    details: dict[str, Any] = Field(default_factory=dict)

    @field_validator("device_id")
    @classmethod
    def device_id_must_be_v4(cls, value: UUID) -> UUID:
        if value.version != 4:
            raise ValueError("device_id must be a UUID v4")
        return value

    @field_validator("occurred_at")
    @classmethod
    def occurred_at_must_be_timezone_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("occurred_at must include a timezone")
        return value.astimezone(timezone.utc)


class IncidentOutput(BaseModel):
    incident_id: UUID
    device_id: UUID
    category: str
    description: str
    occurred_at: datetime
    received_at: datetime
    status: str
    details: dict[str, Any]
    duplicate: bool = False


class IncidentPage(BaseModel):
    total: int
    items: list[IncidentOutput]


class StabilityTestInput(MonitorInput):
    device_id: UUID
    test_id: UUID
    definition: dict[str, Any]
    started_at: datetime
    ended_at: datetime
    result: Literal["passed", "failed", "error", "aborted"]
    errors: list[str] = Field(default_factory=list)
    metrics: dict[str, Any] = Field(default_factory=dict)
    summary: str = Field(min_length=1, max_length=4000)

    @field_validator("device_id")
    @classmethod
    def device_id_must_be_v4(cls, value: UUID) -> UUID:
        if value.version != 4:
            raise ValueError("device_id must be a UUID v4")
        return value

    @field_validator("started_at", "ended_at")
    @classmethod
    def timestamps_must_be_timezone_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("timestamps must include a timezone")
        return value.astimezone(timezone.utc)

    @model_validator(mode="after")
    def end_must_not_precede_start(self):
        if self.ended_at < self.started_at:
            raise ValueError("ended_at must be greater than or equal to started_at")
        return self


class StabilityTestOutput(BaseModel):
    test_id: UUID
    device_id: UUID
    definition: dict[str, Any]
    started_at: datetime
    ended_at: datetime
    duration_seconds: float
    result: str
    errors: list[str]
    metrics: dict[str, Any]
    summary: str
    received_at: datetime
    duplicate: bool = False


class StabilityTestPage(BaseModel):
    total: int
    items: list[StabilityTestOutput]

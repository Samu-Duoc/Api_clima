import asyncio
import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit
from uuid import uuid4
from unittest.mock import patch

from fastapi import HTTPException, Request, Response
from pydantic import ValidationError
from sqlalchemy import create_engine, func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from database.connection import Base, get_db
from database.models import (
    EjecucionRobot,
    EventoSupervisor,
    EstadoSupervisor,
    RegistroClima,
    RegistroSismo,
    TrabajoRobot,
)
from database.monitor_models import (
    MonitorAuditEvent,
    MonitorBase,
    MonitorDevice,
    MonitorDeviceCredential,
    MonitorDeviceEnrollment,
    MonitorIncident,
    MonitorMetricSample,
    MonitorStabilityTest,
    MonitorUserCredential,
)
from main import app
from routers.monitor_robot import (
    create_device_incident,
    create_device_stability_test,
    device as get_device_endpoint,
    devices,
    device_metrics,
    enroll_device,
    heartbeat,
)
from routers.monitor_schemas import (
    DeviceEnrollmentInput,
    HeartbeatInput,
    IncidentInput,
    StabilityTestInput,
)
from services.monitor_admin import (
    issue_device_enrollment,
    provision_device,
    provision_user,
    rotate_device_credential,
)
from services.monitor_auth import hash_token, require_device_credential
from services.monitor_enrollment import redeem_device_enrollment
from services.monitor_robot import connection_status


MONITOR_TABLES = [
    MonitorDevice.__table__,
    MonitorDeviceCredential.__table__,
    MonitorDeviceEnrollment.__table__,
    MonitorUserCredential.__table__,
    MonitorMetricSample.__table__,
    MonitorIncident.__table__,
    MonitorStabilityTest.__table__,
    MonitorAuditEvent.__table__,
]
LEGACY_TABLES = [
    EjecucionRobot.__table__,
    EventoSupervisor.__table__,
    EstadoSupervisor.__table__,
    RegistroClima.__table__,
    RegistroSismo.__table__,
    TrabajoRobot.__table__,
]


class MonitorRobotTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite+pysqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(bind=self.engine, tables=LEGACY_TABLES)
        MonitorBase.metadata.create_all(bind=self.engine, tables=MONITOR_TABLES)
        self.session_factory = sessionmaker(
            bind=self.engine,
            autoflush=False,
            expire_on_commit=False,
        )
        self.db = self.session_factory()
        app.dependency_overrides[get_db] = self._override_get_db
        self.local_test_mode_patch = patch.dict(
            os.environ,
            {"MONITOR_LOCAL_TEST_MODE": ""},
        )
        self.local_test_mode_patch.start()

    def tearDown(self):
        self.local_test_mode_patch.stop()
        app.dependency_overrides.pop(get_db, None)
        self.db.close()
        self.engine.dispose()

    def _override_get_db(self):
        yield self.db

    def _request(self, client_host="127.0.0.1", server_host="127.0.0.1"):
        return Request(
            {
                "type": "http",
                "scheme": "http",
                "server": (server_host, 8001),
                "client": (client_host, 123),
                "headers": [
                    (b"host", f"{server_host}:8001".encode("ascii")),
                ],
                "path": "/",
                "query_string": b"",
            }
        )

    def _http_request(
        self,
        method,
        target,
        payload=None,
        headers=None,
        client_host="testclient",
        server_host="testserver",
    ):
        body = b"" if payload is None else json.dumps(payload).encode("utf-8")
        request_headers = [
            (b"content-length", str(len(body)).encode("ascii")),
        ]
        if payload is not None:
            request_headers.append((b"content-type", b"application/json"))
        for name, value in (headers or {}).items():
            request_headers.append((name.lower().encode("latin-1"), value.encode("latin-1")))

        parsed = urlsplit(target)
        incoming = [{"type": "http.request", "body": body, "more_body": False}]
        sent = []

        async def receive():
            if incoming:
                return incoming.pop(0)
            return {"type": "http.disconnect"}

        async def send(message):
            sent.append(message)

        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": parsed.path,
            "raw_path": parsed.path.encode("ascii"),
            "query_string": parsed.query.encode("ascii"),
            "headers": request_headers,
            "client": (client_host, 123),
            "server": (server_host, 8001),
            "root_path": "",
            "app": app,
        }
        asyncio.run(app(scope, receive, send))
        status_code = next(
            message["status"]
            for message in sent
            if message["type"] == "http.response.start"
        )
        response_body = b"".join(
            message.get("body", b"")
            for message in sent
            if message["type"] == "http.response.body"
        )
        return status_code, json.loads(response_body) if response_body else None

    def _provision_device(self):
        device_id = uuid4()
        token = "device-secret-" + uuid4().hex * 2
        provision_device(self.db, device_id, token, "test-operator")
        return device_id, token

    def test_device_must_be_provisioned_before_heartbeat(self):
        with self.assertRaises(HTTPException) as error:
            require_device_credential(
                self.db,
                uuid4(),
                "unknown-device-token-" + "x" * 32,
                "monitor:heartbeat:write",
            )
        self.assertEqual(error.exception.status_code, 401)

    def test_device_enrollment_is_scoped_single_use_and_rotates_credential(self):
        device_id = uuid4()
        enrollment_code = issue_device_enrollment(
            self.db,
            device_id,
            "test-operator",
        )

        result = enroll_device(
            DeviceEnrollmentInput(
                device_id=device_id,
                enrollment_code=enrollment_code,
            ),
            db=self.db,
        )
        self.assertEqual(result.device_id, device_id)
        credential = self.db.scalar(
            select(MonitorDeviceCredential).where(
                MonitorDeviceCredential.device_id == device_id,
                MonitorDeviceCredential.is_active.is_(True),
            )
        )
        self.assertEqual(credential.key_hash, hash_token(result.device_token))
        self.assertIn("monitor:heartbeat:write", credential.scopes)
        self.assertIn("monitor:incidents:write", credential.scopes)
        self.assertNotIn("monitor:tests:write", credential.scopes)

        with self.assertRaises(HTTPException) as error:
            redeem_device_enrollment(self.db, device_id, enrollment_code)
        self.assertEqual(error.exception.status_code, 401)

        replacement_code = issue_device_enrollment(
            self.db,
            device_id,
            "test-operator",
            replace_active=True,
        )
        redeem_device_enrollment(self.db, device_id, replacement_code)
        self.db.refresh(credential)
        self.assertFalse(credential.is_active)

    def test_device_enrollment_code_cannot_authorize_another_device(self):
        device_id = uuid4()
        other_device_id = uuid4()
        enrollment_code = issue_device_enrollment(
            self.db,
            device_id,
            "test-operator",
        )

        with self.assertRaises(HTTPException) as error:
            redeem_device_enrollment(self.db, other_device_id, enrollment_code)
        self.assertEqual(error.exception.status_code, 401)

    def test_heartbeat_uses_server_time_and_unknown_token_status(self):
        device_id, token = self._provision_device()
        payload = HeartbeatInput(
            device_id=device_id,
            agent_version="1.0.0",
            hostname="test-host",
            operating_system={
                "name": "Windows",
                "version": "11",
                "architecture": "x64",
            },
            agent_status="running",
            rocketbot_status="stopped",
            token_monitor_status="unknown",
            cpu_percent=12.5,
            memory_percent=30,
            observed_at=datetime.now(timezone.utc) - timedelta(minutes=5),
        )

        result = heartbeat(
            payload=payload,
            db=self.db,
            token=token,
            request=self._request(),
        )
        stored = self.db.get(MonitorDevice, device_id)

        self.assertEqual(result.connection_status, "online")
        self.assertEqual(result.token_monitor_status, "unknown")
        self.assertIsNone(result.token_expires_at)
        stored_last_seen = stored.last_seen_at.replace(tzinfo=timezone.utc)
        self.assertEqual(stored_last_seen, result.last_seen_at)
        stored_observed_at = stored.last_observed_at.replace(tzinfo=timezone.utc)
        self.assertEqual(stored_observed_at, payload.observed_at)
        stored_registered_at = stored.registered_at.replace(tzinfo=timezone.utc)
        self.assertEqual(stored_registered_at, result.received_at)
        samples = self.db.scalars(
            select(MonitorMetricSample).where(
                MonitorMetricSample.device_id == device_id
            )
        ).all()
        self.assertEqual(len(samples), 1)
        self.assertEqual(samples[0].cpu_percent, 12.5)
        self.assertEqual(samples[0].memory_percent, 30)

    def test_metric_history_is_scoped_to_registered_device_and_read_permission(self):
        device_id, device_token = self._provision_device()
        user_token = "metrics-reader-" + uuid4().hex * 2
        provision_user(
            self.db,
            "dashboard-user",
            user_token,
            ["monitor:read"],
            "test-operator",
        )
        heartbeat(
            payload=HeartbeatInput(
                device_id=device_id,
                agent_version="1.0.0",
                hostname="test-host",
                operating_system={
                    "name": "Windows",
                    "version": "11",
                    "architecture": "x64",
                },
                agent_status="active",
                rocketbot_status="running",
                cpu_percent=None,
                memory_percent=44.5,
                observed_at=datetime.now(timezone.utc),
            ),
            db=self.db,
            token=device_token,
            request=self._request(),
        )

        page = device_metrics(
            device_id=device_id,
            db=self.db,
            token=user_token,
            request=self._request(),
            limit=10,
        )
        self.assertEqual(page.total, 1)
        self.assertEqual(len(page.items), 1)
        self.assertIsNone(page.items[0].cpu_percent)
        self.assertEqual(page.items[0].memory_percent, 44.5)

        with self.assertRaises(HTTPException) as error:
            device_metrics(
                device_id=device_id,
                db=self.db,
                token=device_token,
                request=self._request(),
                limit=10,
            )
        self.assertEqual(error.exception.status_code, 401)

    def test_heartbeat_without_available_metrics_does_not_create_sample(self):
        device_id, token = self._provision_device()
        heartbeat(
            payload=HeartbeatInput(
                device_id=device_id,
                agent_version="1.0.0",
                hostname="test-host",
                operating_system={
                    "name": "Windows",
                    "version": "11",
                    "architecture": "x64",
                },
                agent_status="active",
                rocketbot_status="unknown",
                observed_at=datetime.now(timezone.utc),
            ),
            db=self.db,
            token=token,
            request=self._request(),
        )
        self.assertEqual(
            self.db.scalar(select(func.count()).select_from(MonitorMetricSample)),
            0,
        )

    def test_incident_is_idempotent_and_conflicting_reuse_is_rejected(self):
        device_id, token = self._provision_device()
        incident_id = uuid4()
        payload = IncidentInput(
            device_id=device_id,
            incident_id=incident_id,
            category="rocketbot_stopped",
            description="RocketBot is not running",
            occurred_at=datetime.now(timezone.utc),
        )
        first = create_device_incident(
            payload=payload,
            response=Response(status_code=201),
            db=self.db,
            token=token,
            request=self._request(),
        )
        duplicate_response = Response(status_code=201)
        duplicate = create_device_incident(
            payload=payload,
            response=duplicate_response,
            db=self.db,
            token=token,
            request=self._request(),
        )
        self.assertFalse(first.duplicate)
        self.assertTrue(duplicate.duplicate)
        self.assertEqual(duplicate_response.status_code, 200)
        self.assertEqual(
            self.db.scalar(select(func.count()).select_from(MonitorIncident)),
            1,
        )

        conflicting_payload = payload.model_copy(
            update={"description": "Different payload"}
        )
        with self.assertRaises(HTTPException) as error:
            create_device_incident(
                payload=conflicting_payload,
                response=Response(),
                db=self.db,
                token=token,
                request=self._request(),
            )
        self.assertEqual(error.exception.status_code, 409)

    def test_stability_test_is_stored_as_reported_without_execution(self):
        device_id, token = self._provision_device()
        payload = StabilityTestInput(
            device_id=device_id,
            test_id=uuid4(),
            definition={"name": "external-check", "version": 1},
            started_at=datetime.now(timezone.utc) - timedelta(minutes=2),
            ended_at=datetime.now(timezone.utc),
            result="passed",
            metrics={"cpu_percent": 20},
            summary="Completed by external runner",
        )

        result = create_device_stability_test(
            payload=payload,
            response=Response(),
            db=self.db,
            token=token,
        )
        self.assertEqual(result.result, "passed")
        self.assertGreater(result.duration_seconds, 0)
        self.assertEqual(
            self.db.scalar(select(func.count()).select_from(MonitorStabilityTest)),
            1,
        )

    def test_dashboard_device_listing_has_stable_cursor_snapshot(self):
        self._provision_device()
        self._provision_device()
        self._provision_device()
        user_token = "dashboard-secret-" + uuid4().hex * 2
        provision_user(
            self.db,
            "dashboard-user",
            user_token,
            ["monitor:read"],
            "test-operator",
        )

        first = devices(
            db=self.db,
            token=user_token,
            request=self._request(),
            limit=2,
            cursor=None,
        )
        second = devices(
            db=self.db,
            token=user_token,
            request=self._request(),
            limit=2,
            cursor=first.next_cursor,
        )

        self.assertEqual(len(first.items), 2)
        self.assertEqual(len(second.items), 1)
        self.assertEqual(first.snapshot, second.snapshot)
        self.assertIsNone(second.next_cursor)
        self.assertEqual(
            len({item.device_id for item in first.items + second.items}),
            3,
        )
        self.assertEqual(
            {item.connection_status for item in first.items + second.items},
            {"never_seen"},
        )

    def test_dashboard_identity_scope_is_separate_from_device_auth(self):
        device_id, _ = self._provision_device()
        user_token = "read-only-user-" + uuid4().hex * 2
        provision_user(
            self.db,
            "read-only-user",
            user_token,
            ["monitor:read"],
            "test-operator",
        )

        with self.assertRaises(HTTPException) as error:
            get_device_endpoint(device_id, db=self.db, token=user_token)
        self.assertEqual(error.exception.status_code, 403)

        with self.assertRaises(HTTPException) as error:
            devices(
                db=self.db,
                token=None,
                request=self._request(),
                limit=50,
                cursor=None,
            )
        self.assertEqual(error.exception.status_code, 401)

    def test_invalid_cursor_returns_bad_request(self):
        user_token = "dashboard-secret-" + uuid4().hex * 2
        provision_user(
            self.db,
            "dashboard-user",
            user_token,
            ["monitor:read"],
            "test-operator",
        )
        with self.assertRaises(HTTPException) as error:
            devices(
                db=self.db,
                token=user_token,
                request=self._request(),
                limit=50,
                cursor="invalid",
            )
        self.assertEqual(error.exception.status_code, 400)

    def test_local_test_mode_accepts_loopback_heartbeat_and_reads_without_tokens(self):
        device_id = uuid4()
        payload = {
            "device_id": str(device_id),
            "agent_version": "1.0.0",
            "hostname": "local-test-host",
            "operating_system": {
                "name": "Windows",
                "version": "11",
                "architecture": "x64",
            },
            "agent_status": "running",
            "rocketbot_status": "stopped",
            "cpu_percent": 12.5,
            "memory_percent": 30,
            "observed_at": datetime.now(timezone.utc).isoformat(),
        }

        with patch.dict(os.environ, {"MONITOR_LOCAL_TEST_MODE": "1"}):
            status_code, body = self._http_request(
                "POST",
                "/api/monitor-robot/v1/heartbeat",
                payload,
                client_host="127.0.0.1",
                server_host="127.0.0.1",
            )
            self.assertEqual(status_code, 200)
            self.assertEqual(body["device_id"], str(device_id))
            self.assertIsNotNone(self.db.get(MonitorDevice, device_id))
            self.assertEqual(
                self.db.scalar(
                    select(func.count()).select_from(MonitorMetricSample)
                ),
                1,
            )
            self.assertEqual(
                self.db.scalar(
                    select(func.count()).select_from(MonitorDeviceCredential)
                ),
                0,
            )

            status_code, page = self._http_request(
                "GET",
                "/api/monitor-robot/v1/devices",
                client_host="127.0.0.1",
                server_host="127.0.0.1",
            )
            self.assertEqual(status_code, 200)
            self.assertEqual(len(page["items"]), 1)

    def test_local_test_mode_rejects_non_loopback_requests(self):
        with patch.dict(os.environ, {"MONITOR_LOCAL_TEST_MODE": "1"}):
            status_code, _ = self._http_request(
                "GET",
                "/api/monitor-robot/v1/devices",
                client_host="192.0.2.10",
                server_host="127.0.0.1",
            )
            host_header_status, _ = self._http_request(
                "GET",
                "/api/monitor-robot/v1/devices",
                client_host="127.0.0.1",
                server_host="testserver",
            )
        self.assertEqual(status_code, 401)
        self.assertEqual(host_header_status, 401)

    def test_http_validation_and_authentication_statuses(self):
        status_code, _ = self._http_request("GET", "/api/monitor-robot/v1/devices")
        self.assertEqual(status_code, 401)

        payload = {
            "device_id": str(uuid4()),
            "agent_version": "1.0.0",
            "hostname": "test-host",
            "operating_system": {
                "name": "Windows",
                "version": "11",
                "architecture": "x64",
            },
            "agent_status": "running",
            "rocketbot_status": "unknown",
            "token_monitor_status": "valid",
            "observed_at": datetime.now(timezone.utc).isoformat(),
        }
        status_code, _ = self._http_request(
            "POST",
            "/api/monitor-robot/v1/heartbeat",
            payload,
            {"X-Monitor-Device-Token": "unknown-device-token-" + "x" * 32},
        )
        self.assertEqual(status_code, 422)

    def test_monitor_validation_errors_do_not_echo_secret_input(self):
        private_value = "never-echo-this-test-value"
        payload = {
            "device_id": str(uuid4()),
            "agent_version": "1.0.0",
            "hostname": "test-host",
            "operating_system": {
                "name": "Windows",
                "version": "11",
                "architecture": "x64",
            },
            "agent_status": "running",
            "rocketbot_status": "unknown",
            "observed_at": datetime.now(timezone.utc).isoformat(),
            "unexpected_token": private_value,
        }
        status_code, body = self._http_request(
            "POST",
            "/api/monitor-robot/v1/heartbeat",
            payload,
            {"X-Monitor-Device-Token": "unknown-device-token-" + "x" * 32},
        )
        self.assertEqual(status_code, 422)
        self.assertNotIn(private_value, json.dumps(body))

    def test_monitor_database_errors_are_sanitized_in_responses_and_logs(self):
        private_value = "database-parameter-test-secret"
        error = OperationalError(
            "SELECT key_hash",
            {"key_hash": private_value},
            Exception(private_value),
        )
        with patch.object(self.db, "scalar", side_effect=error):
            with self.assertLogs("uvicorn.error", level="ERROR") as captured:
                status_code, body = self._http_request(
                    "GET",
                    "/api/monitor-robot/v1/devices",
                    headers={"X-Monitor-User-Token": "user-token-" + "x" * 32},
                )
        self.assertEqual(status_code, 503)
        self.assertNotIn(private_value, json.dumps(body))
        self.assertNotIn(private_value, "\n".join(captured.output))

    def test_http_incident_retry_returns_created_then_ok(self):
        device_id, token = self._provision_device()
        payload = {
            "device_id": str(device_id),
            "incident_id": str(uuid4()),
            "category": "rocketbot_stopped",
            "description": "RocketBot is not running",
            "occurred_at": datetime.now(timezone.utc).isoformat(),
            "details": {},
        }
        headers = {"X-Monitor-Device-Token": token}

        first_status, first_body = self._http_request(
            "POST", "/api/monitor-robot/v1/incidents", payload, headers
        )
        retry_status, retry_body = self._http_request(
            "POST", "/api/monitor-robot/v1/incidents", payload, headers
        )
        self.assertEqual(first_status, 201)
        self.assertFalse(first_body["duplicate"])
        self.assertEqual(retry_status, 200)
        self.assertTrue(retry_body["duplicate"])

    def test_rocketbot_receipt_persists_then_appears_in_read_endpoints(self):
        api_key = "rocketbot-test-api-key"
        occurred_at = datetime.now(timezone.utc).isoformat()
        payload = {
            "clave_ejecucion": "rocketbot-regression-001",
            "computador": "rocketbot-test-host",
            "origen": "Rocketbot",
            "timestamp": occurred_at,
            "status": "completada",
            "estaciones_procesadas": 1,
            "alertas_detectadas": 1,
            "semaforo_global": "AMARILLO",
            "estaciones": [
                {
                    "ciudad": "Santiago",
                    "temperatura": 21.5,
                    "humedad": 42,
                    "viento_velocidad": 4.2,
                    "precipitacion_mm": 0,
                    "condicion": "soleado",
                }
            ],
            "sismos": [
                {
                    "id": "test-usgs-event-001",
                    "lugar": "Centro de prueba",
                    "magnitud": 2.4,
                    "profundidad_km": 10,
                    "hora": occurred_at,
                }
            ],
            "archivos_generados": {"reporte": "reporte-test.pdf"},
        }
        headers = {"X-API-Key": api_key}
        with patch.dict(os.environ, {"API_KEY": api_key}):
            unauthorized_status, _ = self._http_request(
                "POST", "/api/recepcion", payload
            )
            status_code, receipt = self._http_request(
                "POST", "/api/recepcion", payload, headers
            )
            duplicate_status, duplicate = self._http_request(
                "POST", "/api/recepcion", payload, headers
            )
        self.assertEqual(unauthorized_status, 401)
        self.assertEqual(status_code, 201)
        self.assertTrue(receipt["success"])
        self.assertEqual(receipt["confirmacion"], "procesada")
        self.assertEqual(receipt["resumen"]["clima_insertados"], 1)
        self.assertEqual(receipt["resumen"]["sismos_insertados"], 1)
        self.assertEqual(duplicate_status, 201)
        self.assertEqual(duplicate["confirmacion"], "ya_procesada")
        self.assertEqual(
            self.db.scalar(select(func.count()).select_from(EjecucionRobot)),
            1,
        )

        executions_status, executions = self._http_request(
            "GET", "/api/ejecuciones"
        )
        logs_status, logs = self._http_request(
            "GET", "/api/logs"
        )
        climate_status, climate = self._http_request("GET", "/api/clima")
        earthquakes_status, earthquakes = self._http_request("GET", "/api/sismos")
        self.assertEqual(executions_status, 200)
        self.assertEqual(logs_status, 200)
        self.assertEqual(climate_status, 200)
        self.assertEqual(earthquakes_status, 200)
        self.assertEqual(executions["datos"][0]["computador"], "rocketbot-test-host")
        self.assertEqual(executions["datos"][0]["clave_ejecucion"], payload["clave_ejecucion"])
        self.assertEqual(logs["total"], 1)
        self.assertEqual(climate["total"], 1)
        self.assertEqual(earthquakes["total"], 1)

    def test_execution_and_job_history_are_read_only_and_paginated(self):
        created_at = datetime(2026, 12, 6, 18, 0, tzinfo=timezone.utc)
        for execution_id in (101, 102, 103):
            self.db.add(
                EjecucionRobot(
                    id=execution_id,
                    clave_ejecucion=f"execution-{execution_id}",
                    computador=None if execution_id == 103 else "PC-01",
                    origen="Rocketbot",
                    estaciones_procesadas=execution_id,
                    alertas_detectadas=None,
                    fecha_inicio=created_at,
                    fecha_fin=(
                        created_at - timedelta(seconds=1)
                        if execution_id == 103 else None
                    ),
                    estado="completada",
                    fecha_creacion=created_at,
                )
            )
        for job_id in (201, 202, 203):
            self.db.add(
                TrabajoRobot(
                    id=job_id,
                    clave_solicitud=f"request-{job_id}",
                    tipo="CARGAR_NUEVO_TOKEN",
                    robot="Clima",
                    origen="dashboard",
                    estado="PENDIENTE",
                    agente_id=None if job_id == 203 else f"agent-{job_id}",
                    intentos=1,
                    intentos_maximos=3,
                    fecha_creacion=created_at,
                    etapas_completadas="[]",
                )
            )
        self.db.commit()
        executions_before = self.db.scalar(
            select(func.count()).select_from(EjecucionRobot)
        )
        jobs_before = self.db.scalar(
            select(func.count()).select_from(TrabajoRobot)
        )
        unauthenticated_status, _ = self._http_request(
            "GET", "/api/ejecuciones?limite=1"
        )
        unauthenticated_jobs_status, _ = self._http_request(
            "GET", "/api/robot/trabajos?limite=1"
        )
        self.assertEqual(unauthenticated_status, 200)
        self.assertEqual(unauthenticated_jobs_status, 200)

        first_status, first_page = self._http_request(
            "GET", "/api/ejecuciones?limite=1&offset=0"
        )
        second_status, second_page = self._http_request(
            "GET", "/api/ejecuciones?limite=1&offset=1"
        )
        jobs_status, jobs_page = self._http_request(
            "GET", "/api/robot/trabajos?limite=2&offset=0"
        )
        empty_jobs_status, empty_jobs_page = self._http_request(
            "GET", "/api/robot/trabajos?limite=2&offset=10"
        )
        self.assertEqual(
            (first_status, second_status, jobs_status, empty_jobs_status),
            (200, 200, 200, 200),
        )
        self.assertEqual(first_page["total"], 3)
        self.assertEqual(second_page["total"], 3)
        self.assertEqual(first_page["datos"][0]["id"], 103)
        self.assertEqual(second_page["datos"][0]["id"], 102)
        self.assertIsNone(first_page["datos"][0]["computador"])
        self.assertIsNone(first_page["datos"][0]["alertas_detectadas"])
        self.assertIsNone(first_page["datos"][0]["duracion_segundos"])
        self.assertEqual(jobs_page["total"], 3)
        self.assertEqual([job["id"] for job in jobs_page["datos"]], [203, 202])
        self.assertIsNone(jobs_page["datos"][0]["agente_id"])
        self.assertEqual(empty_jobs_page["total"], 3)
        self.assertEqual(empty_jobs_page["datos"], [])
        self.assertEqual(
            self.db.scalar(select(func.count()).select_from(EjecucionRobot)),
            executions_before,
        )
        self.assertEqual(
            self.db.scalar(select(func.count()).select_from(TrabajoRobot)),
            jobs_before,
        )

    def test_rocketbot_persistence_errors_do_not_log_request_credentials(self):
        api_key = "rocketbot-request-test-secret"
        payload_secret = "sql-parameter-test-secret"
        error = OperationalError(
            "INSERT INTO ejecuciones_robot",
            {"mensaje": payload_secret},
            Exception(payload_secret),
        )
        with patch.dict(os.environ, {"API_KEY": api_key}):
            with patch.object(self.db, "scalar", side_effect=error):
                with self.assertLogs("uvicorn.error", level="ERROR") as captured:
                    status_code, body = self._http_request(
                        "POST",
                        "/api/recepcion",
                        {"clave_ejecucion": "failure-test"},
                        {"X-API-Key": api_key},
                    )
        self.assertEqual(status_code, 503)
        self.assertNotIn(api_key, json.dumps(body))
        self.assertNotIn(payload_secret, json.dumps(body))
        self.assertNotIn(api_key, "\n".join(captured.output))
        self.assertNotIn(payload_secret, "\n".join(captured.output))

    def test_legacy_supervisor_heartbeat_keeps_agent_auth_and_contract(self):
        agent_key = "legacy-agent-test-key"
        with patch.dict(os.environ, {"AGENT_API_KEY": agent_key}):
            status_code, body = self._http_request(
                "POST",
                "/api/robot/agente/heartbeat",
                {
                    "agent_id": "robot-regression-agent",
                    "estado": "ACTIVO",
                    "detalle": "Heartbeat de regresión",
                },
                {"X-Agent-Api-Key": agent_key},
            )
        self.assertEqual(status_code, 200)
        self.assertTrue(body["success"])
        self.assertNotIn(agent_key, json.dumps(body))
        state = self.db.scalar(
            select(EstadoSupervisor).where(
                EstadoSupervisor.agente_id == "robot-regression-agent"
            )
        )
        self.assertEqual(state.estado, "ACTIVO")
        self.assertEqual(
            self.db.scalar(select(func.count()).select_from(EventoSupervisor)),
            1,
        )
    def test_device_key_rotation_revokes_previous_secret_and_audits(self):
        device_id, old_token = self._provision_device()
        stored_credential = self.db.scalar(
            select(MonitorDeviceCredential).where(
                MonitorDeviceCredential.device_id == device_id
            )
        )
        self.assertNotEqual(stored_credential.key_hash, old_token)
        new_token = "rotated-device-secret-" + uuid4().hex * 2
        rotate_device_credential(
            self.db,
            device_id,
            new_token,
            "test-operator",
        )

        with self.assertRaises(HTTPException):
            require_device_credential(
                self.db,
                device_id,
                old_token,
                "monitor:heartbeat:write",
            )
        self.assertIsNotNone(
            require_device_credential(
                self.db,
                device_id,
                new_token,
                "monitor:heartbeat:write",
            )
        )
        self.assertEqual(
            self.db.scalar(select(func.count()).select_from(MonitorAuditEvent)),
            2,
        )

    def test_validation_rejects_non_unknown_token_state_and_naive_time(self):
        common = {
            "device_id": uuid4(),
            "agent_version": "1.0.0",
            "hostname": "test-host",
            "operating_system": {
                "name": "Windows",
                "version": "11",
                "architecture": "x64",
            },
            "agent_status": "running",
            "rocketbot_status": "unknown",
            "observed_at": datetime.now(timezone.utc),
        }
        with self.assertRaises(ValidationError):
            HeartbeatInput(**common, token_monitor_status="valid")
        with self.assertRaises(ValidationError):
            HeartbeatInput(
                **{**common, "observed_at": datetime.now()},
            )

    def test_connection_status_uses_server_side_last_seen(self):
        now = datetime.now(timezone.utc)
        self.assertEqual(connection_status(None, now), "never_seen")
        self.assertEqual(connection_status(now, now), "online")
        self.assertEqual(
            connection_status(now - timedelta(minutes=5), now),
            "disconnected",
        )

    def test_openapi_keeps_old_routes_and_adds_monitor_routes(self):
        paths = app.openapi()["paths"]
        old_paths = {
            "/": {"get"},
            "/test-db": {"get"},
            "/health": {"get"},
            "/api/clima": {"get"},
            "/api/clima/ciudad/{ciudad}": {"get"},
            "/api/clima/rango": {"get"},
            "/api/clima/reciente": {"get"},
            "/api/sismos": {"get"},
            "/api/sismos/magnitud": {"get"},
            "/api/sismos/rango": {"get"},
            "/api/sismos/recientes": {"get"},
            "/api/recepcion": {"post"},
            "/api/ejecuciones": {"get"},
            "/api/logs": {"get"},
            "/api/robot/supervisor/estado": {"get"},
            "/api/robot/supervisor/eventos": {"get"},
            "/api/robot/agente/estado": {"get"},
            "/api/robot/trabajos/solicitar": {"post"},
            "/api/robot/agente/siguiente": {"post"},
            "/api/robot/agente/heartbeat": {"post"},
            "/api/robot/trabajos/{trabajo_id}": {"get"},
            "/api/robot/trabajos/{trabajo_id}/iniciar": {"post"},
            "/api/robot/trabajos/{trabajo_id}/finalizar": {"post"},
            "/api/robot/trabajos/{trabajo_id}/error": {"post"},
            "/api/robot/trabajos/{trabajo_id}/etapa": {"post"},
        }
        for path, methods in old_paths.items():
            self.assertTrue(methods.issubset(paths.get(path, {}).keys()), path)
        for path in (
            "/api/monitor-robot/v1/heartbeat",
            "/api/monitor-robot/v1/devices",
            "/api/monitor-robot/v1/devices/{device_id}",
            "/api/monitor-robot/v1/devices/{device_id}/metrics",
            "/api/monitor-robot/v1/incidents",
            "/api/monitor-robot/v1/devices/{device_id}/incidents",
            "/api/monitor-robot/v1/stability-tests",
            "/api/monitor-robot/v1/devices/{device_id}/stability-tests",
        ):
            self.assertIn(path, paths)

    def test_monitor_schema_is_separate_from_legacy_create_tables_metadata(self):
        self.assertNotIn("monitor_devices", Base.metadata.tables)
        self.assertIn("monitor_devices", MonitorBase.metadata.tables)


if __name__ == "__main__":
    unittest.main()

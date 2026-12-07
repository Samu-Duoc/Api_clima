-- Version 20261206_001: additive Monitor Robot V1 schema.
-- Creates only missing tables and indexes. Contains no DML and does not
-- modify legacy tables or provision devices/credentials.

CREATE TABLE IF NOT EXISTS public.monitor_devices (
    device_id UUID NOT NULL,
    hostname VARCHAR(255),
    os_name VARCHAR(100),
    os_version VARCHAR(100),
    os_architecture VARCHAR(100),
    agent_version VARCHAR(100),
    provisioned_at TIMESTAMPTZ NOT NULL,
    registered_at TIMESTAMPTZ,
    last_seen_at TIMESTAMPTZ,
    last_observed_at TIMESTAMPTZ,
    agent_status VARCHAR(50),
    rocketbot_status VARCHAR(50),
    cpu_percent DOUBLE PRECISION,
    memory_percent DOUBLE PRECISION,
    CONSTRAINT monitor_devices_pkey PRIMARY KEY (device_id)
);

CREATE TABLE IF NOT EXISTS public.monitor_device_credentials (
    credential_id UUID NOT NULL,
    device_id UUID NOT NULL,
    key_hash VARCHAR(64) NOT NULL,
    scopes JSON NOT NULL,
    is_active BOOLEAN NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    revoked_at TIMESTAMPTZ,
    CONSTRAINT monitor_device_credentials_pkey PRIMARY KEY (credential_id),
    CONSTRAINT monitor_device_credentials_device_id_fkey
        FOREIGN KEY (device_id)
        REFERENCES public.monitor_devices (device_id)
        ON DELETE RESTRICT,
    CONSTRAINT monitor_device_credentials_key_hash_key UNIQUE (key_hash)
);

CREATE TABLE IF NOT EXISTS public.monitor_user_credentials (
    credential_id UUID NOT NULL,
    subject VARCHAR(255) NOT NULL,
    key_hash VARCHAR(64) NOT NULL,
    scopes JSON NOT NULL,
    is_active BOOLEAN NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    revoked_at TIMESTAMPTZ,
    CONSTRAINT monitor_user_credentials_pkey PRIMARY KEY (credential_id),
    CONSTRAINT monitor_user_credentials_key_hash_key UNIQUE (key_hash)
);

CREATE TABLE IF NOT EXISTS public.monitor_incidents (
    record_id UUID NOT NULL,
    incident_id UUID NOT NULL,
    device_id UUID NOT NULL,
    category VARCHAR(60) NOT NULL,
    description TEXT NOT NULL,
    occurred_at TIMESTAMPTZ NOT NULL,
    received_at TIMESTAMPTZ NOT NULL,
    status VARCHAR(30) NOT NULL,
    details JSON NOT NULL,
    request_digest VARCHAR(64) NOT NULL,
    CONSTRAINT monitor_incidents_pkey PRIMARY KEY (record_id),
    CONSTRAINT monitor_incidents_device_id_fkey
        FOREIGN KEY (device_id)
        REFERENCES public.monitor_devices (device_id)
        ON DELETE RESTRICT,
    CONSTRAINT uq_monitor_incident_device_id
        UNIQUE (device_id, incident_id)
);

CREATE TABLE IF NOT EXISTS public.monitor_stability_tests (
    record_id UUID NOT NULL,
    test_id UUID NOT NULL,
    device_id UUID NOT NULL,
    definition JSON NOT NULL,
    started_at TIMESTAMPTZ NOT NULL,
    ended_at TIMESTAMPTZ NOT NULL,
    duration_seconds DOUBLE PRECISION NOT NULL,
    result VARCHAR(30) NOT NULL,
    errors JSON NOT NULL,
    metrics JSON NOT NULL,
    summary TEXT NOT NULL,
    request_digest VARCHAR(64) NOT NULL,
    received_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT monitor_stability_tests_pkey PRIMARY KEY (record_id),
    CONSTRAINT monitor_stability_tests_device_id_fkey
        FOREIGN KEY (device_id)
        REFERENCES public.monitor_devices (device_id)
        ON DELETE RESTRICT,
    CONSTRAINT uq_monitor_test_device_test
        UNIQUE (device_id, test_id)
);

CREATE TABLE IF NOT EXISTS public.monitor_audit_events (
    event_id UUID NOT NULL,
    actor_subject VARCHAR(255) NOT NULL,
    action VARCHAR(80) NOT NULL,
    target_type VARCHAR(60) NOT NULL,
    target_id VARCHAR(255) NOT NULL,
    details JSON NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT monitor_audit_events_pkey PRIMARY KEY (event_id)
);

CREATE INDEX IF NOT EXISTS ix_monitor_devices_last_seen_at
    ON public.monitor_devices (last_seen_at);
CREATE INDEX IF NOT EXISTS ix_monitor_devices_provisioned_id
    ON public.monitor_devices (provisioned_at, device_id);

CREATE INDEX IF NOT EXISTS ix_monitor_device_credentials_device_active
    ON public.monitor_device_credentials (device_id, is_active);
CREATE UNIQUE INDEX IF NOT EXISTS ux_monitor_device_credentials_one_active
    ON public.monitor_device_credentials (device_id)
    WHERE is_active = true;

CREATE INDEX IF NOT EXISTS ix_monitor_user_credentials_subject_active
    ON public.monitor_user_credentials (subject, is_active);

CREATE INDEX IF NOT EXISTS ix_monitor_incidents_device_occurred
    ON public.monitor_incidents (device_id, occurred_at);

CREATE INDEX IF NOT EXISTS ix_monitor_stability_tests_device_started
    ON public.monitor_stability_tests (device_id, started_at);

CREATE INDEX IF NOT EXISTS ix_monitor_audit_events_created
    ON public.monitor_audit_events (created_at);
CREATE INDEX IF NOT EXISTS ix_monitor_audit_events_actor_created
    ON public.monitor_audit_events (actor_subject, created_at);

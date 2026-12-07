-- Version 20261206_003: one-time, administrator-issued device enrollment.
-- Additive; existing credentials and device data remain unchanged.

CREATE TABLE IF NOT EXISTS public.monitor_device_enrollments (
    enrollment_id UUID NOT NULL,
    device_id UUID NOT NULL,
    code_hash VARCHAR(64) NOT NULL,
    created_by VARCHAR(255) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    consumed_at TIMESTAMPTZ,
    CONSTRAINT monitor_device_enrollments_pkey PRIMARY KEY (enrollment_id),
    CONSTRAINT monitor_device_enrollments_device_id_fkey
        FOREIGN KEY (device_id)
        REFERENCES public.monitor_devices (device_id)
        ON DELETE RESTRICT,
    CONSTRAINT monitor_device_enrollments_code_hash_key UNIQUE (code_hash)
);

CREATE INDEX IF NOT EXISTS ix_monitor_device_enrollments_device_expiry
    ON public.monitor_device_enrollments (device_id, expires_at);

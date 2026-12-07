-- Version 20261206_002: persist historical device CPU/RAM samples.
-- Additive and idempotent; does not alter existing rows or legacy tables.

CREATE TABLE IF NOT EXISTS public.monitor_metric_samples (
    sample_id UUID NOT NULL,
    device_id UUID NOT NULL,
    observed_at TIMESTAMPTZ NOT NULL,
    received_at TIMESTAMPTZ NOT NULL,
    cpu_percent DOUBLE PRECISION,
    memory_percent DOUBLE PRECISION,
    CONSTRAINT monitor_metric_samples_pkey PRIMARY KEY (sample_id),
    CONSTRAINT monitor_metric_samples_device_id_fkey
        FOREIGN KEY (device_id)
        REFERENCES public.monitor_devices (device_id)
        ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS ix_monitor_metric_samples_device_received
    ON public.monitor_metric_samples (device_id, received_at, sample_id);

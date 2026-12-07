-- Retira solo las tablas del supervisor/agente/monitor ya sin consumidores.
-- Requisito operativo: tomar y verificar un pg_dump completo antes de aplicar.
-- La migración exige una confirmación explícita en esta sesión para reducir
-- el riesgo de ejecución accidental; no elimina clima, sismos, ejecuciones ni
-- destinatarios_correo.
DO $$
DECLARE
    umbrales_con_datos BOOLEAN;
BEGIN
    IF current_setting('app.backup_verified', true) IS DISTINCT FROM 'true' THEN
        RAISE EXCEPTION 'Respaldo no confirmado: ejecute SET app.backup_verified = ''true'' solo después de verificar el pg_dump';
    END IF;
    IF to_regclass('public.umbrales_clima') IS NOT NULL THEN
        EXECUTE 'SELECT EXISTS (SELECT 1 FROM public.umbrales_clima)'
            INTO umbrales_con_datos;
        IF umbrales_con_datos THEN
            RAISE EXCEPTION 'umbrales_clima contiene datos; no se eliminará automáticamente';
        END IF;
    END IF;
END
$$;

DROP TABLE IF EXISTS public.monitor_device_enrollments RESTRICT;
DROP TABLE IF EXISTS public.monitor_device_credentials RESTRICT;
DROP TABLE IF EXISTS public.monitor_metric_samples RESTRICT;
DROP TABLE IF EXISTS public.monitor_incidents RESTRICT;
DROP TABLE IF EXISTS public.monitor_stability_tests RESTRICT;
DROP TABLE IF EXISTS public.monitor_user_credentials RESTRICT;
DROP TABLE IF EXISTS public.monitor_audit_events RESTRICT;
DROP TABLE IF EXISTS public.monitor_devices RESTRICT;
DROP TABLE IF EXISTS public.estado_supervisor RESTRICT;
DROP TABLE IF EXISTS public.eventos_supervisor RESTRICT;
DROP TABLE IF EXISTS public.trabajos_robot RESTRICT;
DROP TABLE IF EXISTS public.umbrales_clima RESTRICT;

# Contrato implementado: Monitor Robot v1

Este documento describe los endpoints, esquemas y persistencia de Monitor Robot v1
implementados en FastAPI, Mini Agent y Dashboard.

## Endpoints

Prefijo: `/api/monitor-robot/v1`.

| Método | Ruta | Acceso |
| --- | --- | --- |
| GET | `/summary` | Pública; agregados globales, con supresión para grupos pequeños |
| POST | `/enroll` | Código administrativo de un solo uso, ligado a `device_id`, con expiración |
| POST | `/heartbeat` | Credencial individual de dispositivo; scope `monitor:heartbeat:write` |
| GET | `/devices` | Credencial de usuario; scope `monitor:read` |
| GET | `/devices/{device_id}` | Credencial de usuario; scope `monitor:identity:read` |
| GET | `/devices/{device_id}/metrics` | Credencial de usuario; scope `monitor:read` |
| POST | `/incidents` | Credencial individual de dispositivo; scope `monitor:incidents:write` |
| GET | `/devices/{device_id}/incidents` | Credencial de usuario; scope `monitor:read` |
| POST | `/stability-tests` | Credencial individual de dispositivo; scope `monitor:tests:write` |
| GET | `/devices/{device_id}/stability-tests` | Credencial de usuario; scope `monitor:read` |

El agente usa `X-Monitor-Device-Token`. La ruta pública `/summary` devuelve conteos
globales de equipos por estado, promedios globales de CPU/RAM y conteos agregados
de ejecuciones. No incluye identificadores, nombres, timestamps ni registros
individuales. Los conteos se suprimen cuando hay menos de cinco equipos
provisionados, y cada promedio se suprime cuando tiene menos de cinco valores
disponibles. Las rutas de lectura detallada siguen requiriendo
`X-Monitor-User-Token`; la API no devuelve ni registra los secretos. Las
credenciales aprovisionadas deben ser aleatorias y de alta entropía (mínimo 32
caracteres). El comando `python -m scripts.monitor_admin` solicita los secretos
con entrada oculta y registra el usuario local que ejecuta la operación en la
auditoría.

El aprovisionamiento crea primero una fila de equipo sin datos de registro y una
credencial individual. Un equipo desconocido no puede registrarse por heartbeat.
El primer heartbeat autenticado completa su hostname, sistema operativo, versión y
`registered_at`. La rotación revoca las credenciales anteriores antes de habilitar
la nueva; la revocación y el aprovisionamiento generan eventos de auditoría.

### Enrolamiento automático del Mini Agent

Para evitar copiar una credencial permanente al computador, una persona con
acceso administrativo a la base emite un código aleatorio de un solo uso ligado
al UUID persistente del equipo. El servidor conserva solo su hash, invalida
códigos anteriores sin consumir y el código expira a los 20 minutos por defecto.
`POST /enroll` exige tanto ese código como el mismo UUID, lo consume en una
transacción y crea/rota la credencial de dispositivo con los scopes ya existentes.
El endpoint devuelve la credencial permanente una sola vez; conocer un `device_id`
no permite solicitarla.

El Mini Agent la canjea por HTTPS, la protege localmente con Windows DPAPI y la
asocia al usuario de Windows, la URL de API y el `device_id`. Los heartbeats
posteriores siguen usando `X-Monitor-Device-Token` y el mecanismo de validación
actual. Si una credencial es revocada, el agente elimina la copia local y requiere
un nuevo código administrativo para enrolarse otra vez. No se altera la
autenticación de lectura del Dashboard.

Antes de habilitar el endpoint en FastAPI, aplicar la migración aditiva
`database/migrations/20261206_003_monitor_device_enrollment.sql`. Desde la carpeta
`Api_clima`, la persona autorizada puede emitir un código para el UUID mostrado
en `%LOCALAPPDATA%\\MeteoStream\\MiniAgent\\device_identity.json`:

```powershell
.\.venv\Scripts\python.exe -m scripts.monitor_admin issue-device-enrollment <device-uuid-v4>
```

El código aparece una sola vez en la consola administrativa y debe entregarse al
computador por un canal seguro; el Mini Agent lo solicita con entrada oculta al
iniciar por primera vez.

Para una renovación planificada mientras el agente aún está conectado, incluir
`--replace-active`; la credencial anterior se revoca al emitir el nuevo código,
el agente detecta HTTP 401 y solicita el código nuevo:

```powershell
.\.venv\Scripts\python.exe -m scripts.monitor_admin issue-device-enrollment <device-uuid-v4> --replace-active
```

Tras aplicar y aprobar la migración, las operaciones administrativas disponibles
son, por ejemplo:

```powershell
.\.venv\Scripts\python.exe -m scripts.monitor_admin provision-device <device-uuid-v4>
.\.venv\Scripts\python.exe -m scripts.monitor_admin rotate-device <device-uuid-v4>
.\.venv\Scripts\python.exe -m scripts.monitor_admin provision-user <subject> --scopes monitor:read monitor:identity:read
```

El programa solicita los secretos sin mostrarlos y no los devuelve. Estos comandos
escriben datos en la base configurada; no deben ejecutarse hasta que las tablas
hayan sido aprobadas y creadas.

## Heartbeat y estado

El heartbeat requiere `device_id` UUID v4, `agent_version`, `hostname`,
`operating_system` (`name`, `version`, `architecture`), `agent_status`,
`rocketbot_status`, `observed_at` con zona horaria y métricas opcionales
`cpu_percent` y `memory_percent` entre 0 y 100. `token_monitor_status` solo acepta
`unknown`; no se infiere expiración.

`last_seen_at` y `received_at` usan el reloj del servidor. `connection_status` se
calcula al responder: `never_seen` si no existe heartbeat, `online` durante los
120 segundos posteriores al último heartbeat y `disconnected` después. El estado
reportado por el agente no determina la conexión.

Cada heartbeat aceptado que incluye al menos una métrica guarda también una muestra
histórica en `monitor_metric_samples`. La tabla conserva `observed_at`,
`received_at`, `cpu_percent` y `memory_percent`; no se hace backfill a partir de
los valores actuales de `monitor_devices`. El endpoint de lectura devuelve el total
de muestras y las más recientes ordenadas por `received_at` y `sample_id`.

## Paginación de equipos

`GET /devices?limit=50&cursor=...` devuelve `items`, `next_cursor` y `snapshot`.
El cursor es Base64 URL-safe de una estructura versionada con el instante de
snapshot y el último `device_id`. El snapshot fija la pertenencia de equipos
provisionados para recorrer las páginas; los valores de estado de cada equipo
reflejan su valor actual al responder cada página. El cursor no es una credencial y
no sustituye la autorización.

## Incidencias y pruebas

`POST /incidents` exige `device_id`, `incident_id` UUID, una categoría conocida,
descripción, `occurred_at` con zona horaria y metadatos JSON. La misma combinación
de equipo e identificador con el mismo contenido se responde como duplicado sin
crear otra fila; contenido distinto con el mismo identificador devuelve HTTP 409.
Las categorías iniciales cubren desconexión/recuperación del backend,
RocketBot detenido/recuperado y error de observación.

`POST /stability-tests` solo persiste un resultado ya ejecutado externamente:
`test_id`, definición, inicio/término, resultado, errores, métricas y resumen. La
duración se calcula a partir de inicio y término. Este módulo no ejecuta BAT,
RocketBot, comandos ni procesos.

## Persistencia y migración propuesta (no ejecutada)

Las tablas nuevas propuestas son:

- `monitor_devices`: UUID v4, hostname/sistema operativo/agente, fecha de
  aprovisionamiento/registro y último heartbeat/observación/métricas.
- `monitor_device_credentials`: hash único de clave individual, scopes, estado
  activo y fechas de creación/revocación; FK a `monitor_devices`.
- `monitor_device_enrollments`: hash único de códigos de un solo uso, equipo
  asociado, emisor y fechas de expiración/consumo; FK a `monitor_devices`.
- `monitor_user_credentials`: subject de dashboard, hash único, scopes y estado;
  separado de las credenciales de equipos.
- `monitor_incidents`: UUID de incidencia, FK a equipo, categoría, descripción,
  fechas de evento/recepción, estado, JSON de detalles y digest de idempotencia.
- `monitor_metric_samples`: FK a equipo, hora observada/recibida y valores
  opcionales de CPU y RAM por heartbeat.
- `monitor_stability_tests`: FK a equipo, identificador de prueba, definición,
  inicio/término/duración, resultado, errores/métricas/resumen y digest de
  idempotencia.
- `monitor_audit_events`: actor local, acción, objetivo y fecha; nunca contiene
  secretos.

Índices propuestos: `monitor_devices(provisioned_at, device_id)`,
`monitor_devices(last_seen_at)`, hashes únicos de credenciales, credenciales por
equipo/estado (incluido un índice parcial único para una credencial activa por
equipo) y usuario/estado, incidencias por equipo/fecha, muestras por equipo/recepción,
pruebas por equipo/inicio,
y auditoría por fecha y actor/fecha. Las FK solo relacionan las tablas nuevas; no
se alteran ni referencian las tablas de clima, sismos o el supervisor existente.
Los modelos usan un `MetaData` separado para que el `create_tables()` legado no
cree estas tablas. La migración base `20261206_001_monitor_robot_v1.sql` contiene
el esquema principal; la migración aditiva
`20261206_002_monitor_metric_samples.sql` crea solo el historial CPU/RAM. La
segunda se aplicó y verificó en Neon: las siete tablas esperadas existen, la tabla
de muestras tiene sus seis columnas, FK e índice, y no contiene muestras iniciales.
No se hace backfill ni se modifican tablas legacy.
La migración `20261206_003_monitor_device_enrollment.sql` añade únicamente la
tabla de códigos de enrolamiento y su índice; requiere aplicarse antes de usar
`POST /enroll`.

## Bloqueos de autenticación legacy

La recepción legacy solo valida `X-API-Key` cuando `API_KEY` está configurada; si
falta, acepta la solicitud sin esa credencial. Las rutas POST del supervisor sí
fallan con HTTP 503 cuando `AGENT_API_KEY` no está configurada. En el entorno local
revisado ambas variables estaban ausentes. Este comportamiento se conserva por
compatibilidad y queda como riesgo pendiente: coordinar las claves y los headers
con los clientes existentes antes de exigir cambios de autenticación o exponer la
API fuera de localhost.

Las rutas GET legacy de ejecuciones, logs y estado/eventos del supervisor tampoco
exigen credenciales actualmente. Se mantienen sin cambios para no alterar clientes
existentes; definir y coordinar una política de lectura autenticada queda pendiente
antes de exponer esos datos fuera del entorno local.

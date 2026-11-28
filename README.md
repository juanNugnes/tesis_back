# Backend de análisis de hábitos de uso

API modular para recibir métricas diarias agregadas de uso de dispositivos de perfiles infantiles de 6 a 12 años. El sistema evita almacenar nombres completos, documentos, mensajes, fotografías, contactos, ubicación precisa o contenido interno de aplicaciones. Sus niveles de riesgo son indicadores de comportamiento y **no son diagnósticos médicos ni psicológicos**.

## Arquitectura

Es una sola aplicación FastAPI organizada en capas: rutas HTTP → servicios → repositorios → modelos SQLAlchemy. `AnalysisService` orquesta `BaselineService`, `RulesService` y la interfaz `MLService`. Actualmente se inyecta `MockMLService`, que siempre produce un resultado neutral; esto permite reemplazarlo por un modelo real sin cambiar la API.

## Inicio con Docker

```bash
cp .env.example .env
docker compose up --build
```

La API queda disponible en `http://localhost:8000`, Swagger en `http://localhost:8000/docs` y OpenAPI en `http://localhost:8000/openapi.json`. El contenedor ejecuta `alembic upgrade head` antes de iniciar.

## Desarrollo local

Para Analytics Docker `04f1e3a`, ver [configuracion, ensayo aislado y recuperacion](docs/analytics-docker-local.md).
El backend local con mensajes adultos y Alembic `0015` esta documentado en [despliegue y respaldo verificado](docs/backend-local-deployment.md).

Requiere Python 3.11 o superior y una instancia de PostgreSQL.

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
copy .env.example .env
alembic upgrade head
uvicorn app.main:app --reload
```

Si PostgreSQL corre en el host, cambie `db` por `localhost` en `DATABASE_URL`.

Para crear una migración futura:

```bash
alembic revision --autogenerate -m "descripcion"
alembic upgrade head
```

## Pruebas

```bash
pytest
```

Las pruebas usan una base SQLite temporal y cubren creación/validación de perfiles, registro y duplicación de métricas, historial y análisis mock.

## Endpoints

- `POST /api/v1/profiles`
- `GET /api/v1/profiles/{profile_id}`
- `PUT /api/v1/profiles/{profile_id}`
- `POST /api/v1/profiles/{profile_id}/devices`
- `POST /api/v1/profiles/{profile_id}/device-link-codes`
- `POST /api/v1/device-links/claim`
- `POST /api/v1/profiles/{profile_id}/adult-link-codes`
- `POST /api/v1/adult/profile-links/claim`
- `POST /api/v1/auth/adult/otp/request`
- `POST /api/v1/auth/adult/otp/verify`
- `GET /api/v1/auth/adult/me`
- `GET /api/v1/adult/profiles`
- `GET /api/v1/profiles/{profile_id}/adult-messages/history` (AdultBearer, vinculo y representante verificado; [contrato y pendientes](docs/adult-messages-backend.md))
- Productor y scheduler semanal internos: [ventanas reales verificadas](docs/adult-messages-real-producer.md) y [activación shadow/real](docs/adult-messages-weekly-scheduler.md).
- `GET /api/v1/profiles/{profile_id}/representative-verification`
- `POST /api/v1/profiles/{profile_id}/consents`
- `GET /api/v1/profiles/{profile_id}/consents/current`
- `POST /api/v1/profiles/{profile_id}/consents/{consent_id}/revoke`
- `POST /api/v1/profiles/{profile_id}/experimental-pmum/responses`
- `GET /api/v1/profiles/{profile_id}/experimental-pmum/latest`
- `GET /api/v1/profiles/{profile_id}/settings`
- `PUT /api/v1/profiles/{profile_id}/settings`
- `GET /api/v1/profiles/{profile_id}/activity-preferences`
- `PUT /api/v1/profiles/{profile_id}/activity-preferences`
- `POST /api/v1/profiles/{profile_id}/activity-suggestions`
- `POST /api/v1/profiles/{profile_id}/activity-selections`
- `POST /api/v1/profiles/{profile_id}/historical-submissions`
- `POST /api/v1/profiles/{profile_id}/historical-submissions/{submission_id}/retry`
- `POST /api/v1/profiles/{profile_id}/contexts`
- `GET /api/v1/profiles/{profile_id}/contexts`
- `GET /api/v1/profiles/{profile_id}/contexts/active`
- `PUT /api/v1/profiles/{profile_id}/contexts/{context_id}`
- `DELETE /api/v1/profiles/{profile_id}/contexts/{context_id}`
- `POST /api/v1/profiles/{profile_id}/usage`
- `GET /api/v1/profiles/{profile_id}/usage`
- `GET /api/v1/profiles/{profile_id}/usage/{date}`
- `POST /api/v1/profiles/{profile_id}/analysis`
- `GET /api/v1/profiles/{profile_id}/analysis`
- `GET /api/v1/profiles/{profile_id}/analysis/latest`
- `GET /health`

## Contexto informado por el adulto

Los contextos son datos temporales del producto asociados a un perfil. No modifican el analisis ni generan recomendaciones automaticamente. Los tipos admitidos son `VACATION`, `ILLNESS`, `SCHOOL_ACTIVITY`, `ROUTINE_CHANGE` y `OTHER`.

Ejemplo para crear un contexto:

```http
POST /api/v1/profiles/{profile_id}/contexts
Content-Type: application/json

{
  "type": "VACATION",
  "start_date": "2026-10-01",
  "end_date": "2026-10-07",
  "description": null
}
```

La respuesta contiene el recurso persistido:

```json
{
  "id": "<uuid>",
  "profile_id": "<uuid>",
  "type": "VACATION",
  "start_date": "2026-10-01",
  "end_date": "2026-10-07",
  "description": null,
  "created_at": "<datetime>",
  "updated_at": "<datetime>"
}
```

`GET /api/v1/profiles/{profile_id}/contexts/active` devuelve los contextos cuya fecha de inicio ya llego y que no tienen fecha de fin o todavia no finalizaron.

## Preferencias y necesidades para actividades

Cada perfil puede tener un recurso actual de preferencias. `PUT /api/v1/profiles/{profile_id}/activity-preferences` funciona como upsert y como actualizacion parcial. `GET` devuelve un estado neutral sin crear una fila cuando todavia no existe configuracion.

Intereses admitidos: `DRAWING_CREATING`, `READING_STORIES`, `MUSIC`, `GAMES_CHALLENGES`, `OUTDOORS`, `MOVEMENT`, `BUILDING`, `WRITING`, `IMAGINATIVE_PLAY`.

Caracteristicas a evitar: `RUNNING`, `JUMPING`, `PROLONGED_STANDING`, `ARMS_HANDS_USE`, `VISUAL_PRECISION`, `LOUD_SOUNDS`, `HIGH_STIMULATION`, `PROLONGED_CONCENTRATION`.

El endpoint de sugerencias acepta los contextos `voluntary` y `bedtime`, requiere
un `DeviceBearer` perteneciente al Profile y obtiene las preferencias persistidas
del backend. `HttpActivitySelectorGateway` consume el adapter experimental local
del servicio interno unificado `analytics`, mediante
`POST /v1/activities/select`. En Docker se configura con:

```text
ANALYTICS_SERVICE_URL=http://analytics:8765
ANALYTICS_SERVICE_TOKEN=<secreto backend-a-analytics>
ANALYTICS_TIMEOUT_SECONDS=5
```

El token de servicio es independiente de DeviceBearer y AdultBearer. Una lista
vacia o una respuesta funcional `status=unavailable` son resultados validos;
timeout, conexion, HTTP inesperado o respuesta invalida se devuelven como una
falla tecnica `503`.
El despliegue Compose que incluya analytics debe incorporarlo con el nombre de
servicio `analytics` en la misma red interna; el backend no necesita publicar su
puerto hacia el host.

Mientras no exista un mapping aprobado, una pregunta omitida
(`considerations_answered=false`) o una lista con consideraciones se envia como
`eligibility_state=unknown`, sin `eligibility`. Solamente una respuesta explicita
de "Ninguna" (`considerations_answered=true` y lista vacia) se envia como
`eligibility_state=known` con `eligibility={}`. No se traducen consideraciones a
exclusiones, categorias ni niveles de actividad.

Cuando hay actividades, la respuesta incluye un `offer_id` y el backend guarda los
`activity_id` en el mismo orden mostrado. Una respuesta sin actividades usa
`offer_id: null` y no crea una oferta. El dispositivo registra la actividad elegida
con `POST /profiles/{profile_id}/activity-selections`, enviando un `selection_id`
UUID, el `offer_id`, el `activity_id` y `selected_at_epoch_millis`. Reenviar el mismo
payload es idempotente; reutilizar el UUID con datos diferentes devuelve `409`.

Ejemplo con intereses solamente:

```json
{
  "interests": ["DRAWING_CREATING", "MUSIC"]
}
```

Ejemplo con consideraciones permanentes y temporales:

```json
{
  "interests": ["BUILDING"],
  "considerations_answered": true,
  "considerations": [
    {
      "type": "VISUAL",
      "duration_type": "PERMANENT",
      "valid_until": null
    },
    {
      "type": "LOWER_BODY_MOBILITY",
      "duration_type": "TEMPORARY",
      "valid_until": "2026-11-20"
    }
  ],
  "activities_to_avoid": ["RUNNING", "JUMPING"],
  "additional_notes": "Por unos dias conviene evitar actividades de impacto."
}
```

Ejemplo de respuesta explicita sin consideraciones:

```json
{
  "interests": ["BUILDING", "GAMES_CHALLENGES"],
  "considerations_answered": true,
  "considerations": [],
  "activities_to_avoid": [],
  "additional_notes": null
}
```

`considerations_answered: false` representa una pregunta omitida y exige una lista
vacia; `true` con lista vacia representa una respuesta explicita de "Ninguna".
Los tipos admitidos son `UPPER_BODY_MOBILITY`, `LOWER_BODY_MOBILITY`, `VISUAL`,
`AUDITORY` y `SOUND_SENSITIVITY`, sin duplicados. Cada elemento es `PERMANENT`
con `valid_until: null` o `TEMPORARY` con una fecha no vencida obligatoria. Estas
consideraciones todavia no alteran los filtros enviados al selector.
`additional_notes` admite hasta 500 caracteres.

## Identidad de dispositivo y bootstrap

Un Profile nuevo se crea junto con una credencial bootstrap opaca de alta entropia:

```text
POST /api/v1/profiles
-> campos de ProfileDetailRead + bootstrap_token + bootstrap_expires_at

POST /api/v1/profiles/{profile_id}/devices
Authorization: Bearer <bootstrap_token>
-> campos de DeviceRead + access_token + token_type + expires_in
```

Los campos existentes de la respuesta de Profile permanecen en el nivel superior para reducir la ruptura del consumidor Android. El bootstrap dura 10 minutos, esta asociado a un solo Profile, se almacena como HMAC-SHA256 y se consume una sola vez dentro de la misma transaccion que crea el Device. `installation_id` sigue siendo solamente un identificador: nunca autoriza una operacion.

El Device JWT HS256 usa un secreto separado y contiene solamente `sub=Device.id`, `type=device_access`, `iat` y `exp`. La autorizacion obtiene `profile_id` desde el Device persistido. Desactivar el Device o el Profile invalida inmediatamente el acceso aunque el JWT no haya expirado.

La recuperacion o alta de otro Device conserva el flujo humano de seis digitos:

```text
Adult autorizado -> POST /profiles/{profile_id}/device-link-codes
Nuevo dispositivo -> POST /device-links/claim
-> Device + ProfileDetailRead + Device access token
```

El codigo `DEVICE_LINK` dura 10 minutos, se almacena como HMAC-SHA256 y se consume una sola vez. El claim no exige Device token porque el codigo temporal es su credencial de recuperacion. Si la instalacion ya corresponde al Profile, devuelve el Device existente y emite un token nuevo sin duplicarlo.

`last_seen_at` se inicializa al registrar o vincular el Device, pero esta version no lo actualiza automaticamente en cada request. La concurrencia se protege con locking y consumo condicional en PostgreSQL; falta una prueba concurrente de integracion contra PostgreSQL porque la suite usa SQLite. Los Profiles cuyo bootstrap nunca se completa requieren una futura politica operativa de limpieza.

## Autenticacion y autorizacion adulta

El flujo adulto MVP usa un OTP numerico de seis digitos y un JWT HS256. El OTP dura 10 minutos, tiene un maximo de 5 intentos y se almacena como HMAC, nunca en texto plano. El JWT contiene solamente `sub`, `type=adult_access`, `iat` y `exp`; los perfiles autorizados se consultan en base de datos en cada operacion.

```text
POST /api/v1/auth/adult/otp/request
POST /api/v1/auth/adult/otp/verify -> Bearer token
GET  /api/v1/auth/adult/me
GET  /api/v1/adult/profiles
```

`ADULT_AUTH_JWT_SECRET` es obligatorio y debe tener al menos 32 caracteres. `EXPOSE_DEV_OTP=true` incluye `dev_code` unicamente cuando `ENVIRONMENT=development`; debe permanecer desactivado fuera del desarrollo. No existe envio real de email todavia: `OtpDeliveryService` es el punto de integracion futuro.

Clasificacion actual de acceso:

| Clase | Endpoints | Estado |
|---|---|---|
| Adult-only | `GET /usage`, `GET /usage/{day}`, todos los `/analysis`, generar `/device-link-codes`, Context CRUD, `/auth/adult/me`, `/adult/profiles` | `AdultBearer` + link activo cuando hay `profile_id` |
| Device-only | `POST /usage`, generar `/adult-link-codes`, `POST /activity-suggestions` | `DeviceBearer` + `Device.profile_id` coincidente; Usage ademas requiere autorizacion de monitoreo vigente |
| Adult-or-Device | Profile GET/PUT, Settings GET/PUT y ActivityPreferences GET/PUT | JWT con type explicito y autorizacion consultada en DB |
| Bootstrap | `POST /profiles`, registrar primer Device y `POST /device-links/claim` | Profile creation publica; registro con `DeviceBootstrapBearer`; claim con codigo temporal |
| Public | OTP request/verify y `/health` | Sin principal previo |

No se usa la ausencia de token como identidad infantil. Un principal autenticado sin acceso recibe `403`; un Device o Adult inactivo recibe `401`. `AdultProfileLink` se crea mediante el claim autenticado descripto a continuacion; ningun endpoint acepta `adult_id` o `profile_id` enviados por el adulto para crear esa relacion.

## Vinculacion AdultAccount - Profile

El dispositivo infantil autenticado puede generar un codigo temporal para vincular su Profile con una cuenta adulta:

```text
POST /api/v1/profiles/{profile_id}/adult-link-codes
-> codigo ADULT_PROFILE_LINK de seis digitos
```

El endpoint exige `DeviceBearer` y comprueba en DB que el Device pertenece al `profile_id` del path. Un Adult JWT, un Device de otro Profile o un `installation_id` sin credencial no autorizan la generacion.

Despues de validar su email mediante OTP, el adulto reclama el codigo con su JWT:

```http
POST /api/v1/adult/profile-links/claim
Authorization: Bearer <adult JWT>
Content-Type: application/json

{
  "code": "728341"
}
```

El DTO admite solamente `code`: `adult_id` se obtiene del JWT validado y `profile_id` se resuelve desde el codigo almacenado. El codigo dura 10 minutos, se guarda como HMAC-SHA256, tiene un solo uso y no puede utilizarse para el purpose `DEVICE_LINK`. El claim bloquea la fila del codigo y confirma en una unica transaccion tanto el `AdultProfileLink` como `used_at`.

Si el vinculo activo ya existe, el claim es idempotente, consume el nuevo codigo y devuelve el mismo vinculo. Si el vinculo fue revocado, responde `409` y no consume el codigo; la reautorizacion se definira junto con consentimiento y verificacion de representante. Un claim exitoso aparece inmediatamente en `GET /api/v1/adult/profiles` y habilita los endpoints adult-only con el mismo JWT, porque la autorizacion consulta la base de datos en cada request.

Este flujo demuestra control del email y posesion del codigo temporal, y crea una relacion tecnica `AdultProfileLink`. No demuestra parentesco, tutela ni representacion legal. Con la configuracion segura por defecto, cada vinculacion nueva crea una `RepresentativeVerification` en estado `PENDING`, que puede actualizarse mediante el proceso manual interno descripto debajo.

## Verificacion manual y consentimiento de monitoreo

El flujo tecnico del MVP es:

```text
Adult autenticado
-> AdultProfileLink activo
-> revision manual de RepresentativeVerification
-> APPROVED
-> aceptacion de una version explicita del aviso de privacidad
-> Consent ACTIVE con purpose USAGE_MONITORING
-> Device habilitado para enviar nuevas metricas Usage
```

El adulto puede consultar su verificacion, otorgar consentimiento, consultar el consentimiento actual y revocarlo mediante los cuatro endpoints de Profile documentados arriba. Todos requieren `AdultBearer` y un `AdultProfileLink` activo. `adult_id` se deriva del JWT y nunca se acepta en path o body. Un grant activo identico es idempotente; una revocacion repetida devuelve el mismo recurso sin agregar otro evento. Volver a consentir despues de una revocacion crea una fila nueva y conserva la historia.

Las finalidades se almacenan normalizadas en `consent_purposes`. Como el MVP admite unicamente `USAGE_MONITORING`, el indice parcial unico sobre Adult/Profile equivale hoy a la regla Adult/Profile/Purpose. Incorporar una segunda finalidad requerira ampliar ese constraint sin cambiar el historial existente.

No existe un endpoint HTTP para aprobar o rechazar la verificacion. En desarrollo u operacion controlada se usa el helper interno:

```bash
python -m scripts.set_representative_verification <adult_id> <profile_id> APPROVED --verified-by manual-mvp
python -m scripts.set_representative_verification <adult_id> <profile_id> REJECTED --verified-by manual-mvp --notes "revision manual"
```

`verified_by` es un identificador operativo provisional hasta que exista identidad administrativa. La revision manual registra resultado y observacion minima; esta etapa no almacena copias de DNI, pasaporte, partidas, fotografias ni otros documentos.

Para simplificar exclusivamente pruebas y demostraciones del MVP puede habilitarse:

```text
AUTO_APPROVE_REPRESENTATIVE_VERIFICATION=true
AUTO_APPROVE_REPRESENTATIVE_EMAIL_ALLOWLIST=<correo-prueba-1>,<correo-prueba-2>
```

El valor por defecto es `false`. La lista debe contener exactamente dos correos completos y distintos, separados por coma; se normalizan espacios extremos y mayusculas. Si el flag esta apagado o la lista esta vacia o mal formada, nadie se autoaprueba. Solo para esos correos, un OTP correcto promueve verificaciones `PENDING` de vinculos activos y perfiles activos; un claim adulto valido tambien puede aprobar su vinculo nuevo o pendiente. No se crean vinculos a partir del OTP. Una verificacion `APPROVED` no se duplica y una `REJECTED` nunca se sobrescribe automaticamente. Cada transicion usa el servicio de verificacion y un unico AuditEvent con `verified_by=automatic-mvp-allowlist`.

La autoaprobacion no crea Consent ni modifica sus reglas: el adulto debe aceptar explicitamente el aviso de privacidad despues de vincularse. Esta opcion es un mecanismo de prueba del MVP, no una verificacion legal de identidad o representacion parental. Fuera de las pruebas cerradas debe mantenerse `AUTO_APPROVE_REPRESENTATIVE_VERIFICATION=false` y usarse el proceso manual o uno verificado. Procedimiento operativo para AWS: [autoaprobacion de pruebas cerradas](docs/representative-auto-approval-closed-mvp.md).

Para aceptar `POST /usage` debe existir al menos un adulto del Profile con vinculo activo, verificacion `APPROVED` y consentimiento `ACTIVE` para `USAGE_MONITORING`. No se exige que todos los adultos vinculados consientan. Un vinculo revocado o una verificacion que luego pasa a `REJECTED` deja de contar aunque el Consent permanezca `ACTIVE`.

La revocacion se aplica al momento de recepcion: el mismo Device JWT recibe `403 Monitoring authorization is not active` en todo POST posterior, incluso si el payload corresponde a una fecha anterior. No hay una excepcion para cargas offline historicas. La revocacion no borra Usage ni Analysis previos; los endpoints adultos de consulta y Analysis conservan su autorizacion historica actual. Supresion y retencion son flujos futuros separados.

Los cambios `APPROVED`, `REJECTED`, `CONSENT_GRANTED` y `CONSENT_REVOKED` generan `AuditEvent` con actor, Profile, resultado y metadata minima. El audit no guarda OTP, JWT, codigos temporales, documentos ni payloads de Usage, y no se usa como fuente de verdad para autorizar.

El email/OTP, `ADULT_PROFILE_LINK` y estos controles no prueban por si solos representacion legal. `RepresentativeVerification` representa un proceso manual MVP. Estos controles implementan requisitos tecnicos del MVP y no constituyen por si solos una evaluacion de cumplimiento legal integral.

## Histórico F12/C1 (endpoint técnico candidato)

`POST /api/v1/profiles/{profile_id}/historical-submissions` es un recorrido
técnico DeviceBearer para una representación F12 ya preparada. No es todavía el
contrato Android definitivo y no recibe exports JSON/JSONL ni ejecuta el
preparador Python. Usa la misma URL, credencial Bearer y timeout internos de
analytics que Activities y PMUM, y llama `POST /v1/historical/evaluate`.

El request candidato es:

```json
{
  "request_id": "fixture-2026-09-01",
  "time_zone": "America/Argentina/Buenos_Aires",
  "measurement_version": "capture-test-v1",
  "representation": {
    "representation_record_id": "valor-del-preparador-reemplazado-por-backend",
    "representation_spec_id": "daily_use_duration_minutes_v2",
    "subject_id": "valor-del-preparador-reemplazado-por-backend",
    "phenomenon": "DAILY_USE_DURATION",
    "interval_start": "2026-09-01T03:00:00+00:00",
    "interval_end": "2026-09-02T03:00:00+00:00",
    "value": 60.0,
    "unit": "minutes",
    "status": "OBSERVED",
    "coverage": {
      "value": null,
      "basis": "daily_capture_completeness_not_quantified"
    },
    "quality_flags": [],
    "provenance": {
      "source_id": "android-usage-events",
      "source_version": "f12-backend-bridge-v1-candidate",
      "source_semantics": "Interactive screen duration on assigned device; user attribution unverified",
      "adapter_version": "v2",
      "input_fingerprint": "<fingerprint-del-preparador>"
    },
    "computed_at": "2026-09-02T03:02:00+00:00"
  }
}
```

El backend obtiene `profile_id` del path autorizado y `device_id` del JWT. La
fila `Device` existente ya representa de forma persistente la asignación
perfil-dispositivo, por lo que su UUID se reutiliza como `assignment_id`; no se
duplica esa relación en otra tabla. `subject_id` y `representation_record_id`
del caller nunca son autoritativos: el backend los reemplaza con identificadores
estables derivados de la asignación, zona, versión de medición, puente y tzdata.
El intervalo debe coincidir exactamente con el día local completo de la zona
IANA declarada.

Antes del primer HTTP se guarda en `historical_submissions` el payload final
completo, su SHA-256 y el `request_id`. Los estados son `PENDING`, `SENDING`,
`PROCESSED`, `CONFLICT` y `TECHNICAL_ERROR`. Un `200 processed`, incluido
`result.evaluation.outcome=ABSTAIN`, queda `PROCESSED`. Un `409` de analytics
queda `CONFLICT`. Timeout, conexión, `5xx` o respuesta inválida quedan como
errores técnicos reintentables; otros errores HTTP quedan técnicos pero no se
reintentan sin corregir su causa.

`POST /api/v1/profiles/{profile_id}/historical-submissions/{submission_id}/retry`
no recibe body: vuelve a enviar el payload congelado con el mismo `request_id` y
actualiza la misma fila. Sólo admite `TECHNICAL_ERROR` marcado reintentable; no
permite usar retry para eludir un conflicto. Los envíos se serializan por serie,
con lock local y reserva durable en base de datos, y un día posterior se bloquea
mientras exista uno anterior sin procesar.

Quedan fuera de este candidato la ingesta Android automática, la ejecución del
preparador, upload de exports, cierre diario, evidencia tardía/correcciones,
configuración C1 calibrada y cualquier alerta o interpretación clínica.

## PMUM-SF experimental

La integracion PMUM-SF experimental es un flujo Adult-only separado de Usage, del historico y del Analysis existente. No usa metricas Android ni las once variables del modelo anterior. Un adulto con `AdultProfileLink` activo crea una revision parental inmutable mediante:

```http
POST /api/v1/profiles/{profile_id}/experimental-pmum/responses
Authorization: Bearer <adult JWT>
Content-Type: application/json

{
  "sex_code": 1,
  "weekday_category": 2,
  "weekend_category": 3,
  "respondent": "parent_or_caregiver",
  "reference_days": 30
}
```

`adult_id` se obtiene exclusivamente del JWT. `age` se copia del Profile bajo el lock que asigna la revision y ambos valores quedan persistidos como snapshot. `sex_code`, `weekday_category` y `weekend_category` admiten `null`; no se infieren desde Profile ni desde Usage. `reference_days` debe enviarse explicitamente.

Cada envio crea una fila nueva con `revision` incremental por Profile. La revision se confirma antes de invocar Python, por lo que una caida externa no elimina la respuesta parental. El backend envia al modelo unicamente `age`, `sex_code`, `weekday_category`, `weekend_category`, `respondent` y `reference_days`; no envia UUID, email, alias, Device, JWT ni otra identidad.

El cliente llama `POST /experimental/pmum-estimate` usando:

```text
ANALYTICS_SERVICE_URL=http://analytics:8765
ANALYTICS_SERVICE_TOKEN=<secreto backend-a-analytics>
ANALYTICS_TIMEOUT_SECONDS=5
```

Activities y PMUM comparten el mismo servicio, timeout y credencial Bearer. El
token no pertenece a un adulto ni a un dispositivo y no debe hardcodearse.

Los resultados persistidos distinguen `estimated`, `unavailable` y `technical_error`. `unavailable` es una abstencion valida y responde normalmente con score nulo. Timeout, conexion, HTTP no exitoso o payload invalido producen un resultado tecnico acotado, tambien con score nulo. `GET /experimental-pmum/latest` devuelve la ultima revision y su estimacion asociada.

`estimated_pmum_sf_mean` es un valor experimental crudo en escala 1-5. No se convierte en riesgo, alerta, diagnostico, severidad, recomendacion o bloqueo, y no esta aprobado para mostrarse a familias.

Permanecen pendientes el texto definitivo de las preguntas, los huecos de categorias horarias originales, el mapping de sexo de Modera a codigos 1/2, la validacion con poblacion argentina, la aprobacion para mostrar resultados a familias, el deploy final del servicio y la distribucion segura del `.joblib`. No se inventan reglas para estos contratos todavia abiertos.

## Metricas agregadas Android

Este circuito recibe exclusivamente instantaneas agregadas. No recibe eventos
originales, no construye F12 y no invoca Analytics. El Device se obtiene del
`DeviceBearer` y el Profile del path; el body no permite declarar una identidad.

Cada POST es una instantanea completa y acumulada para el intervalo declarado:

```http
POST /api/v1/profiles/{profile_id}/usage
Authorization: Bearer <device-access-token>
Content-Type: application/json

{
  "snapshot_id": "7b2cb933-d975-4be9-8870-bd01112ef412",
  "captured_at": "2026-10-16T20:35:42Z",
  "date": "2026-10-16",
  "period_start_at": "2026-10-16T00:00:00-03:00",
  "period_end_at": "2026-10-16T17:35:00-03:00",
  "timezone": "America/Argentina/Buenos_Aires",
  "duration_unit": "MINUTES",
  "measurement_method": "ANDROID_USAGE_STATS_AGGREGATES",
  "calculation_version": "android-collector-1.0",
  "coverage_status": "UNKNOWN",
  "total_usage_minutes": 184,
  "session_count": 21,
  "night_usage_minutes": 14,
  "max_session_minutes": 37,
  "unlock_count": 29,
  "applications": [
    {
      "package_name": "com.example.video",
      "app_name": "Example Video",
      "category": null,
      "usage_minutes": 73
    }
  ],
  "metric_statuses": {
    "total_usage_minutes": "MEASURED",
    "session_count": "MEASURED",
    "night_usage_minutes": "MEASURED",
    "max_session_minutes": "MEASURED",
    "unlock_count": "MEASURED",
    "applications": "MEASURED"
  },
  "night_window": {
    "source": "PROFILE_SLEEP_SCHEDULE",
    "start_local_time": "22:00:00",
    "end_local_time": "07:00:00"
  }
}
```

`period_start_at` es inclusivo y `period_end_at` exclusivo. Identifican el
intervalo consultado; `captured_at` solo indica cuando se genero la instantanea.
Los datetimes incluyen offset, la zona es IANA y el intervalo debe quedar dentro
de `date` en esa zona. El fin no puede ser posterior a la captura.

La unidad contractual es el minuto entero. Android acumula primero la duracion
fuente en milisegundos y aplica `floor(totalMillis / 60000)` una vez por metrica;
para Apps lo hace una vez por paquete. El backend no convierte ni completa datos.
Por redondeos, exclusiones o consultas parciales, Apps no tiene que sumar el mismo
valor que `total_usage_minutes`.

`total_usage_minutes` es la duracion que el colector agregado basado en Android
UsageStats atribuye al uso de aplicaciones en el intervalo. No representa pantalla
encendida, duracion interactiva F12 ni atribucion personal. Los tiempos sumados
entre Devices pueden superponerse.

`session_count` es la cantidad de sesiones delimitadas por el algoritmo identificado
por `calculation_version`; `max_session_minutes` es la mayor de esas sesiones y
`unlock_count` la cantidad de desbloqueos observados por el colector. El backend no
infiere ninguno de esos valores. `applications[].usage_minutes` es la duracion
atribuida a cada package y `category`, cuando llega, se conserva como dato de la
fuente: el backend no clasifica aplicaciones. Ante categorias incompatibles entre
fuentes, el consolidado usa `null`.

`night_usage_minutes` es la interseccion calculada por Android entre ese uso y el
horario local persistido en `night_window`, incluso si cruza medianoche. El backend
no lo estima. Sin informacion suficiente Android envia `null` y el estado causal.

Estados por metrica:

- `MEASURED`: exige valor; cero es una medicion valida.
- `UNAVAILABLE`, `PERMISSION_DENIED` y `CAPTURE_ERROR`: exigen `null`.
- `INCOMPLETE`: admite un valor parcial o `null`.
- Para Apps, `[] + MEASURED` significa medicion valida sin aplicaciones;
  `null` significa que no hubo una medicion utilizable.

La cobertura admite `UNKNOWN` y `PARTIAL`. `UNKNOWN` se conserva mientras no haya
evidencia verificable de continuidad fisica. `PARTIAL` requiere evidencia concreta
de cobertura parcial. Esta version rechaza `COMPLETE` y nunca lo infiere por el
exito tecnico de una consulta.

Una creacion responde `201`; una actualizacion o reintento conocido, `200`. El
header `X-Usage-Write-Result` y el campo `result` contienen `created`, `updated` o
`unchanged`. El body tiene esta forma:

```json
{
  "result": "created",
  "usage": {
    "id": "<daily-usage-uuid>",
    "profile_id": "<profile-uuid>",
    "date": "2026-10-16",
    "total_usage_minutes": 184,
    "session_count": 21,
    "night_usage_minutes": 14,
    "max_session_minutes": 37,
    "unlock_count": 29,
    "applications": [
      {
        "id": "<app-usage-uuid>",
        "daily_usage_id": "<daily-usage-uuid>",
        "package_name": "com.example.video",
        "app_name": "Example Video",
        "category": null,
        "usage_minutes": 73
      }
    ],
    "metric_statuses": {
      "total_usage_minutes": "MEASURED",
      "session_count": "MEASURED",
      "night_usage_minutes": "MEASURED",
      "max_session_minutes": "MEASURED",
      "unlock_count": "MEASURED",
      "applications": "MEASURED"
    },
    "coverage_status": "UNKNOWN",
    "period_start_at": "2026-10-16T03:00:00Z",
    "period_end_at": "2026-10-16T20:35:00Z",
    "timezone": "America/Argentina/Buenos_Aires",
    "duration_unit": "MINUTES",
    "measurement_method": "ANDROID_USAGE_STATS_AGGREGATES",
    "calculation_version": "android-collector-1.0",
    "night_window": {
      "source": "PROFILE_SLEEP_SCHEDULE",
      "start_local_time": "22:00:00",
      "end_local_time": "07:00:00"
    },
    "periods_uniform": true,
    "source_count": 1,
    "sources": [
      {
        "snapshot_id": "7b2cb933-d975-4be9-8870-bd01112ef412",
        "device_id": "<device-uuid>",
        "captured_at": "2026-10-16T20:35:42Z",
        "period_start_at": "2026-10-16T03:00:00Z",
        "period_end_at": "2026-10-16T20:35:00Z",
        "timezone": "America/Argentina/Buenos_Aires",
        "duration_unit": "MINUTES",
        "measurement_method": "ANDROID_USAGE_STATS_AGGREGATES",
        "calculation_version": "android-collector-1.0",
        "coverage_status": "UNKNOWN",
        "total_usage_minutes": 184,
        "session_count": 21,
        "night_usage_minutes": 14,
        "max_session_minutes": 37,
        "unlock_count": 29,
        "applications": [
          {
            "package_name": "com.example.video",
            "app_name": "Example Video",
            "category": null,
            "usage_minutes": 73
          }
        ],
        "metric_statuses": {
          "total_usage_minutes": "MEASURED",
          "session_count": "MEASURED",
          "night_usage_minutes": "MEASURED",
          "max_session_minutes": "MEASURED",
          "unlock_count": "MEASURED",
          "applications": "MEASURED"
        },
        "night_window": {
          "source": "PROFILE_SLEEP_SCHEDULE",
          "start_local_time": "22:00:00",
          "end_local_time": "07:00:00"
        }
      }
    ],
    "created_at": "<datetime>",
    "updated_at": "<datetime>"
  }
}
```

Se conservan todas las instantaneas agregadas aceptadas y un hash canonico.
Reenviar el mismo ID y contenido devuelve `unchanged` aunque ya no sea la cabecera.
El mismo ID con otro contenido devuelve `409 snapshot_conflict`; un ID nuevo mas
antiguo, `409 stale_snapshot`; dos IDs con igual `captured_at`,
`409 ambiguous_order`. Estos `409` son terminales para ese payload. Ante error de
red o `5xx`, Android reintenta exactamente el mismo ID y body.

El consolidado suma duraciones, sesiones, desbloqueos y Apps por paquete entre las
cabeceras vigentes, y toma el maximo de sesion. No suma revisiones del mismo Device.
Si las fuentes tienen periodos, zonas o versiones diferentes, los campos uniformes
quedan `null`, `periods_uniform=false` y `sources` preserva el detalle original.

Las lecturas son Adult-only y los filtros son inclusivos:

```text
GET /api/v1/profiles/{profile_id}/usage
GET /api/v1/profiles/{profile_id}/usage?date_from=2026-10-10&date_to=2026-10-16
GET /api/v1/profiles/{profile_id}/usage/2026-10-16
```

`USAGE_SNAPSHOT_RETENTION_DAYS` deja prevista una politica configurable, pero no
activa borrado automatico. Las instantaneas son necesarias para reintentos
historicos y tienen FK al Profile con eliminacion en cascada para una futura
supresion deliberada del perfil.

## Cambios requeridos en Android

Android debe conservar `bootstrap_token` al crear el Profile, enviarlo como Bearer al registrar el primer Device y reemplazarlo por el `access_token` Device devuelto. Tambien debe guardar el token nuevo recibido por `/device-links/claim`, enviar `DeviceBearer` en Usage, Profile, Settings, ActivityPreferences y generacion de `adult-link-codes`, y borrar o renovar la credencial cuando el backend responda `401`.

No hay refresh token Device en esta etapa. La renovacion requiere un nuevo `DEVICE_LINK`; siguen pendientes una estrategia de refresh/rotacion, limpieza de Profiles huerfanos, UI de revocacion, almacenamiento seguro en Android y hardening productivo.

### Limites de alta y vinculacion

PostgreSQL conserva los intentos en `otp_rate_limit_events` (la misma tabla usada por OTP).
El canje de codigos, la emision de codigos y el alta publica de perfiles devuelven
`429` con `Retry-After` en segundos al superar el cupo. Tambien se contabilizan los
canjes con codigo incorrecto; los codigos y credenciales no se guardan en esa tabla.
La ventana predeterminada es de 15 minutos. `LINK_CLAIM_IP_LIMIT=10` aplica por IP
a cada tipo de canje; `LINK_CLAIM_ADULT_LIMIT=5` aplica ademas a cada cuenta adulta.
`LINK_CODE_ISSUE_PROFILE_LIMIT=5` limita cada tipo de codigo por perfil,
`LINK_CODE_ISSUE_IP_LIMIT=20` por IP y `PROFILE_CREATE_IP_LIMIT=10` el alta por IP.
`LINK_RATE_WINDOW_MINUTES` permite cambiar la ventana. La IP usa la misma politica
de proxies confiables que OTP (`OTP_TRUSTED_PROXY_CIDRS`); en AWS hay que configurar
el peer real de Caddy y no exponer directamente el puerto del backend.
Android no necesita cambiar payloads ni rutas; debe respetar `Retry-After` si recibe 429.

Siguen pendientes una estrategia de refresh/rotacion, acceso/rectificacion/supresion, retencion automatica, exportacion, identidad administrativa y una auditoria legal completa.

La integración controlada del coordinador infantil (sin activación para familias)
se describe en [docs/child-offers-test-integration.md](docs/child-offers-test-integration.md).

## Estado del análisis

No hay un algoritmo de ML real ni umbrales clínicos. `BaselineService` y `RulesService` son puntos de extensión deliberadamente mínimos. El futuro adaptador de ML probablemente cargará un artefacto de scikit-learn y deberá implementar el protocolo definido en `app/services/ml_service.py`.

# Scheduler semanal de mensajes adultos

El scheduler reutiliza `AdultMessageWindowService`,
`AdultMessageWeeklyProducer` y `AdultMessageEvaluationService`. Se ejecuta como
una tarea del ciclo de vida de FastAPI; no agrega endpoints, Redis, Celery ni un
segundo transporte hacia Analytics.

## Activación gradual

Ambos modos están desactivados por defecto:

```dotenv
ADULT_MESSAGES_WEEKLY_SHADOW_ENABLED=false
ADULT_MESSAGES_WEEKLY_REAL_ENABLED=false
ADULT_MESSAGES_WEEKLY_POLL_SECONDS=300
ADULT_MESSAGES_WEEKLY_LEASE_SECONDS=300
ADULT_MESSAGES_WEEKLY_RECOVERY_DAYS=6
ADULT_MESSAGES_WEEKLY_BLOCKED_RETRY_SECONDS=3600
ADULT_MESSAGES_WEEKLY_TECHNICAL_RETRY_SECONDS=300
ADULT_MESSAGES_WEEKLY_MAX_ATTEMPTS=3
```

La primera etapa recomendada habilita solamente
`ADULT_MESSAGES_WEEKLY_SHADOW_ENABLED=true`. Shadow descubre las mismas series,
ejecuta el diagnóstico y persiste `READY` o `BLOCKED`, pero no crea
`AdultMessageEvaluationJob` ni llama a Analytics.

Después de revisar esos resultados se puede habilitar
`ADULT_MESSAGES_WEEKLY_REAL_ENABLED=true`. Los flags son independientes; no es
necesario mantener shadow activo para ejecutar el modo real.

## Lunes local y recuperación

Cada serie candidata se obtiene de preparaciones F12 persistidas y conserva
perfil, dispositivo, `series_id`, versión de medición y zona IANA. El scheduler
convierte el instante actual a esa zona y obtiene el lunes local más reciente.
Solo crea ventanas cuyo `evaluation_date` sea lunes y cuya serie tenga evidencia
dentro de los 28 días anteriores.

`ADULT_MESSAGES_WEEKLY_RECOVERY_DAYS` acota cuántos días después del lunes puede
descubrirse o retomarse la ventana. El valor predeterminado `6` cubre desde el
lunes hasta el domingo de esa semana y evita reconstruir semanas antiguas al
lunes siguiente. Puede reducirse a `0` para ejecutar exclusivamente durante el
lunes.

## Durabilidad y concurrencia

`adult_message_schedule_runs` tiene una identidad única por perfil, serie,
lunes y modo. Cada ejecución conserva diagnóstico, bloqueos, intentos, próxima
fecha de intento, lease y vínculo al trabajo de evaluación real.

El claim es una actualización condicional en la base. Si dos instancias ven la
misma ventana, solo una adquiere el lease. Un lease vencido puede recuperarse
dentro del plazo configurado. La restricción única del scheduler se combina con
`window_fingerprint` y `request_id` del productor para impedir duplicaciones
antes y después de crear el trabajo Analytics.

Una ventana incompleta queda `BLOCKED`, conserva todos los motivos y puede
diagnosticarse nuevamente mientras siga dentro del plazo de recuperación. Una
operación `TECHNICAL_ERROR` reintentable usa el mismo trabajo y cuerpo congelado.
Un trabajo Analytics `SENDING` nunca se reenvía automáticamente: la ejecución
queda `MANUAL_REVIEW` para conciliación explícita por `request_id`.

Las revisiones F12 superiores a 1, correcciones y cambios históricos no
contemplados continúan bloqueados por el diagnóstico y el productor existentes.

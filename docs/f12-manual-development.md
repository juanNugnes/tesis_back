# Procesamiento automático y preparación manual de F12 en desarrollo

`POST /api/v1/profiles/{profile_id}/f12-evidence/v1` recibe y conserva la
evidencia original y registra un trabajo durable. La respuesta HTTP no espera la
preparación F12 ni la evaluación de Analytics C1. Un worker interno separado
puede procesar el trabajo después de la recepción, exclusivamente cuando está
habilitado y el perfil pertenece a su allowlist.

## Procesamiento automático

Las dos variables son obligatorias para permitir trabajo automático:

```dotenv
F12_AUTOMATIC_PROCESSING_ENABLED=true
F12_AUTOMATIC_PROCESSING_PROFILE_IDS=<profile_uuid_1>,<profile_uuid_2>
```

La feature flag permanece desactivada por defecto. La allowlist acepta UUID
separados por comas y aplica un criterio fail-closed: una lista vacía o con una
entrada inválida impide reclamar cualquier trabajo. El mismo filtro se aplica a
trabajos `PENDING` creados con anterioridad, reintentos y recuperación de leases
vencidos; los perfiles excluidos no cambian de estado ni incrementan intentos.

Para cada evidencia elegible (`AVAILABLE`, revisión 1 y día local cerrado), el
worker reutiliza `F12PreparationService` y `F12SubmissionOrchestrator`: prepara
la representación persistida, conserva el `request_id` estable y utiliza el
servicio existente de `historical-submissions` para Analytics C1. Evidencia
`UNAVAILABLE` y revisiones superiores a 1 permanecen bloqueadas por la política
actual. Una submission `SENDING` incierta pasa a revisión manual y nunca se
reenvía a ciegas.

En un entorno compartido no habilitar la flag hasta configurar únicamente los
UUID de validación. Cambiar la allowlist requiere reiniciar el backend para que
el worker lea la nueva configuración.

## Condiciones de la prueba

- Backend, PostgreSQL y Analytics deben ser instancias locales aisladas.
- El perfil, el dispositivo y toda la actividad deben ser inequívocamente
  ficticios.
- La fecha debe ser un día local cerrado y el dispositivo debe conservar los
  `UsageEvents` originales. No se cambia el reloj ni se fabrican eventos.
- La captura y el transporte se habilitan solo en la APK `debug`; las flags
  permanecen desactivadas por defecto y en `release`.
- Para probar el comando manual, el worker F12 y las evaluaciones periódicas
  deben permanecer desactivados.

Antes de capturar, comprobar la zona y la fecha del dispositivo:

```powershell
adb shell getprop persist.sys.timezone
adb shell date -Iseconds
```

Con la APK de desarrollo ya instalada y vinculada al perfil ficticio, ejecutar
una captura controlada:

```powershell
adb shell am broadcast `
  -n com.juan.habitos/com.juan.habitos.diagnostics.F12EvidenceDebugReceiver `
  -a com.juan.habitos.debug.SEND_F12_EVIDENCE `
  --es local_date YYYY-MM-DD `
  --ei revision 1

adb logcat -d -s F12EvidenceDebug:*
```

Un resultado `DELIVERED` informa `capture_id` y `receipt_id`, pero nunca el
token ni los eventos. El multipart recibido debe contener, en este orden,
`previousRun` y `dayRun`. Los límites de `dayRun` tienen que coincidir con la
medianoche inicial y final del día en la zona declarada. Los hashes de cada par
y `content_sha256` se verifican antes de preparar.

Repetir el broadcast con la misma fecha y revisión reutiliza el registro local
ya cifrado. Si está marcado como entregado, Android devuelve el recibo
persistido y no emite otro POST.

## Preparación manual alternativa

Para una prueba local con un perfil inequívocamente ficticio, ejecutar:

```bash
python -m scripts.prepare_f12_evidence <receipt_id> --confirm-fictitious-data
```

Este comando es una alternativa de desarrollo cuando el worker automático está
desactivado. `receipt_id` es el UUID devuelto por el endpoint de evidencia, no
el hash `capture_id`. El comando:

- solo funciona con `ENVIRONMENT=development`;
- exige la confirmación explícita de datos ficticios;
- rechaza PostgreSQL o Analytics fuera de `localhost`, `127.0.0.1`, `db` o
  `analytics`;
- reutiliza idempotentemente la preparación persistida para ese recibo;
- ejecuta el preparador F12 fijado, pero no invoca Analytics C1;
- imprime identificadores, valor y estado preparados, cobertura, indicadores
  de calidad, procedencia, versión de `tzdata` y hashes, pero nunca los eventos
  originales.

Que `dayRun` contenga filas no garantiza un valor observado. Si falta el estado
de pantalla anterior al inicio del día, hay eventos faltantes o la continuidad
no puede verificarse, el preparador devuelve `status=MISSING`, `value=null` y
las banderas de calidad correspondientes. No debe convertirse ese resultado en
cero minutos.

## Evaluación C1 local

La salida incluye `preparation_id`. Solo después de revisarla se permite el
handoff manual a C1 local:

```bash
python -m scripts.submit_f12_preparation <preparation_id> --confirm-fictitious-data
```

Un `PROCESSED` confirma el transporte técnico; el resultado analítico puede ser
`ABSTAIN`. En particular, una representación `MISSING` debe producir abstención
y no `CHANGE` ni `NO_CHANGE`.

Por último, ingresar con la cuenta adulta ficticia y abrir **Análisis →
Evaluaciones históricas C1**. Confirmar en los logs locales un `200` de:

```text
GET /api/v1/profiles/{profile_id}/historical-submissions
```

La tarjeta debe distinguir una abstención por historial insuficiente de otros
motivos de comparación no realizada. Ambos comandos son deliberadamente
manuales: no habilitan workers ni evaluaciones periódicas y no deben utilizarse
con datos personales ni contra AWS. El comando manual y el worker reutilizan la
misma preparación persistida e idempotente; no deben ejecutarse simultáneamente
sobre el mismo recibo durante una validación controlada.

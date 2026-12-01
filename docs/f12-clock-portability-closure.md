# Coherencia temporal y portabilidad del preparador

La política operacional v2 exige `source_created_at <= received_at`, comparando instantes UTC. La igualdad se admite; una fecha de origen posterior a la recepción produce `SOURCE_CLOCK_AFTER_RECEIPT`. Es un control conservador de ingeniería, sin tolerancia temporal implícita. Una subida tardía sigue siendo válida si cumple los restantes controles.

Las auditorías v1 existentes siguen siendo utilizables cuando sus vínculos y fechas persistidas son coherentes. La comprobación temporal se aplica también al leerlas, sin obligar al scheduler a reconstruirlas. Al reutilizar explícitamente una preparación anterior se calcula la auditoría v2 y se conserva la anterior en `operational_quality_history`; se mantiene el cuerpo original de la submission.

Los 21 archivos vendorizados del preparador coinciden con los blobs publicados en `94ff3a82ad3581e74cb6f97449adda264972c61b`. Las huellas anteriores correspondían a CRLF; el manifiesto corregido corresponde a los bytes LF del repositorio. `.gitattributes` fija LF. Para un checkout Windows preexistente puede ejecutarse `python scripts/normalize_pinned_f12_sources.py`: verifica todos los archivos antes de normalizar sus finales de línea y aborta si el contenido difiere. No modifica las evidencias del teléfono.

Se conserva el scheduler semanal, su configuración, sus listas de perfiles y su política de recuperación. No se requiere otra migración ni se cambian las reglas de los avisos.

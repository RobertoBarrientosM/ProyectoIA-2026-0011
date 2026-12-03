# Respaldo, restauración y reversión

## Respaldo

1. Identifica la SQLite efectiva, la versión del código, los catálogos autorizados y el directorio de originales que custodia el equipo. La aplicación guarda PNG de evidencia e información derivada en SQLite. Conserva aparte los PDF, ZIP e imágenes originales según la política aprobada.
2. Genera el respaldo en un archivo nuevo mediante la API de respaldo SQLite. Deja los archivos auxiliares del origen bajo control de SQLite. Si el almacén es antiguo y usa WAL, la API debe leer el estado comprometido junto con el diario activo. Una copia simple del archivo principal durante actividad puede omitir cambios. [API de respaldo de SQLite](https://sqlite.org/backup.html).
3. Registra la hora, versión, modo de diario, huella SHA-256 y recuentos de lotes, páginas, movimientos, aprobaciones, incidencias, auditoría y Excel. Resguarda copia y manifiesto con permisos y retención aprobados.
4. Abre el destino en modo lectura. `PRAGMA integrity_check` debe devolver `ok` y `PRAGMA foreign_key_check` debe devolver cero filas. Verifica tamaños o hashes lógicos de ambas bases con el mismo corte si se requiere conservar exactamente cada fila y cada BLOB.

## Restauración aislada

1. Restaura el respaldo en una carpeta de datos nueva dentro de otra copia de la aplicación. Mantén el respaldo original separado. Para probar con v1.0, verifica que la SQLite restaurada use diario DELETE. Cualquier conversión de diario se ejecuta exclusivamente contra esa copia.
2. Coteja los recuentos y las huellas, luego inicia una sola instancia en loopback tras confirmar que el puerto de ensayo está libre. Verifica que se pueda abrir un lote, consultar el PNG por folio, leer aprobaciones y preparar un Excel. Conserva por separado los eventos de auditoría que genere el ensayo.
3. Conserva el conjunto de código, dependencias, perfil y datos que permitió restaurar. Para una futura promoción, TI debe probar primero la reversión en aislamiento y medir el tiempo real de recuperación.

## Reversión de un futuro despliegue

Ante un fallo crítico, TI detiene la candidata dentro de una ventana acordada y preserva la base vigente y su auditoría. Reinstala la versión anterior y el perfil compatible con el respaldo. Prueba contra una copia antes de recuperar el servicio. Si hubo operaciones desde el respaldo, reconcilia esas operaciones con el estado vigente antes de decidir qué base volverá a operar. Verifica integridad, recuentos, historial, puerto y Excel tras el retorno.

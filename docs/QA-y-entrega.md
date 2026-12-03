# Pruebas y entrega a TI

## Ejecución

Desde una copia con perfil de ejemplo y un entorno instalado con `requirements-windows.lock.txt`, ejecuta:

```powershell
.\scripts\Guias-Patios.ps1 -Accion Pruebas
.\scripts\Guias-Patios.ps1 -Accion VerificarOCR
.\scripts\Guias-Patios.ps1 -Accion Sesiones
```

Si ejecutas Python directamente, prepara las rutas de importación desde la raíz.

```powershell
$env:PYTHONPATH = "$(Join-Path (Get-Location) 'app');$(Join-Path (Get-Location) 'tests')"
.\.venv\Scripts\python.exe -B -X utf8 -m unittest discover -s tests -v
```

La suite heredada tiene 93 pruebas. La entrega añade cinco comprobaciones de logging y ocho de configuración y categorías. El lanzador de pruebas usa el perfil de ensayo. Los documentos, actores, folios e imágenes de las pruebas distribuidas son sintéticos. El ensayo de sesiones usa tres conexiones Streamlit independientes, una base temporal, reinicio del servidor y los motores locales. Deja libre 8509. Escribe los resultados en `evidencia/`, fuera de Git.

| Criterio de aceptación | Comprobación |
| --- | --- |
| Instalación y arranque | Instalar solo lo inventariado para Git en un entorno nuevo de Windows x64. `pip check`, prueba OCR en español, base nueva y HTTP 200. |
| PDF, ZIP, OCR y clasificación | Probar guías rasterizadas y lotes mixtos, conservar todas las filas, descartar copias idénticas y dejar pendientes las discrepancias. Comprobar entradas, salidas, traslados y movimientos directos. |
| Revisión y cobertura | Probar Sí, No, campos precargados, incidencias que sobreviven al reinicio y aprobación protegida contra cambios obsoletos. |
| Descargas | Comparar encabezado y orden de las 12 columnas, excluir pendientes y cantidades inválidas, comprobar archivos parciales y archivados. |
| Buscador y visor | Probar un folio, delimitadores múltiples, ceros iniciales, repetidos y ausentes. En navegador, abrir la página exacta de un PDF multipágina y probar el zoom. |
| Dos y tres sesiones | Procesar cargas concurrentes, revisar registros distintos y simular un conflicto sobre la misma guía. Verificar la integridad tras reiniciar. |
| Históricos | Restaurar una copia autorizada fuera de Git. Cotejar esquema y recuentos, aprobaciones y huellas de filas. Consultar folios y comprobar Excel y auditoría. |
| Preparación de Git | Confirmar inventario local y la exclusión de fuentes privadas, rutas personales obligatorias, bases, documentos, logs, Excel, ruedas, pesos de OCR y respaldos. |

## Ampliar la suite

Coloca un archivo de nombre `test_*.py` en `tests/`. Reutiliza los generadores de `test_v07.py` y `route_fixtures.py` para construir PDF, imágenes y ZIP ficticios en memoria. Crea una SQLite temporal bajo la carpeta de la copia. Para probar cambios en una pestaña, usa `AppTest` con `app/app.py`. Verifica también en navegador si el cambio afecta JavaScript, foco, desplazamiento o descarga. Incluye un caso de fallo reproducible cuando toques OCR, almacenamiento, auditoría o Excel.

El programa de validación usa un perfil ficticio. Antes de la publicación, revisa la lista explícita de archivos compartibles. El perfil privado y los catálogos reales se aprovisionan fuera de Git. Las pruebas con otras máquinas requieren aprobación y un entorno aislado.

## Decisiones pendientes de TI

- **Licencias y seguridad.** Confirmar términos de PyMuPDF, PyMuPDF4LLM y PyMuPDF Layout y conservar avisos de RapidOCR y sus pesos. Aprobar el índice de paquetes y verificar vulnerabilidades contra el inventario exacto antes del despliegue. [Inventario de licencias](../LICENCIAS.md).
- **Plataforma.** Probar instalación, OCR, sesiones y respaldo en la imagen de Windows objetivo y la identidad efectiva del proceso. Aprobar el modo de ejecución de WinRT. Verificar SQLite y la política de diario en disco local.
- **Acceso y datos.** Definir autenticación real, autorización por patio, protección de almacenamiento y retención. Nombre y Patio son declarados. Los filtros de interfaz ofrecen navegación. Los catálogos productivos y los identificadores se entregan por el canal autorizado.
- **Alojamiento y pruebas de campo.** La concurrencia de dos o tres sesiones en un equipo debe complementarse con un piloto desde dos o tres computadores físicos cuando TI autorice servidor, red y proxy compatible con Streamlit.
- **Aprobación de entrega.** Confirmar el repositorio privado corporativo, sus permisos, la inspección final del contenido y la autorización de publicación. La candidata local se evalúa por separado de la promoción oficial.

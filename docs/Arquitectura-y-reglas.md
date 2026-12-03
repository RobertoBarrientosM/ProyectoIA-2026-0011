# Arquitectura, reglas y Excel

## Punto de entrada y dependencias

Desde la raíz, el script de PowerShell ejecuta `app/arrancar.py`. El lanzador obtiene las rutas desde `local_data.py`, toma el bloqueo de instancia y recupera lotes interrumpidos mediante `store.py`. Luego abre `app/app.py` con Streamlit. Los módulos mantienen sus importaciones locales dentro de `app/`.

La interfaz entrega cada lote a `service.py`, que usa `engine.py` para renderizar y leer el documento y `extract.py` para interpretar las filas. La persistencia reside en `store.py`. El visor y el buscador leen las referencias y la evidencia ya guardadas.


| Área | Archivos principales | Responsabilidad |
| --- | --- | --- |
| Aplicación | `app.py`, `work_session.py`, `operator_ui.py`, `simple_review.py` | Carga, identificación declarada, revisión, concurrencia visible y descargas. |
| Importación y OCR | `service.py`, `engine.py`, `extract.py`, `document_dates.py` | Descompresión con límites, lectura de PDF y escaneos, extracción y cotejos localizados. |
| Interpretación | `rules.py`, `material_categories.py`, `observation_routes.py`, `inventory_routes.py`, `center_catalog.py` | Normalización, categorías, rutas, evidencias y efectos de inventario. |
| Persistencia | `local_data.py`, `store.py`, `review_downloads.py` | SQLite local, versiones contra escrituras obsoletas, auditoría y Excel por sesión. |
| Consulta | `guide_search.py`, `guide_search_ui.py`, `document_viewer.py` | Folios exactos mediante consultas parametrizadas en lectura. Recuperación del PNG al visualizar su página. |

La carga registra cada página y sus movimientos o su incidencia; si falló una lectura guarda evidencia para revisión. El visor amplía el PNG persistido. La resolución de rastreo llega hasta la imagen conservada al importar. Buscar un folio o cambiar el zoom no ejecuta OCR. Las coincidencias separan las guías por lote y archivo. Si no se puede vincular inequívocamente el PNG con el folio, se conservan los metadatos y se muestra el aviso correspondiente.

## Dónde mantener cada componente

- **OCR.** Edita `app/engine.py` para motores, renderizado o recortes. `app/extract.py` define cómo leer encabezados y filas. `app/service.py` decide cuándo usar texto digital, OCR o rescate.
- **Reglas y catálogos.** Consulta `app/rules.py`, `app/material_categories.py`, `app/document_rules.py`, `app/observation_routes.py` y `app/inventory_routes.py`. `app/perfil.py` resuelve el modo y el perfil. `app/material_categories.py` comparte el catálogo activo entre OCR y revisión. `app/center_catalog.py` valida centros, alias y huella.
- **Interfaz.** `app/app.py` organiza las pestañas. `app/simple_review.py`, `app/operator_ui.py` y `app/operator_actions.py` reparten la presentación, validación y acciones.
- **Consultas y visor.** `app/guide_search.py` contiene las consultas parametrizadas en modo lectura. `app/guide_search_ui.py` arma la búsqueda y `app/document_viewer.py` concentra los controles del visor.
- **Auditoría y Excel.** `app/store.py` conserva las transacciones, la auditoría y el contrato de columnas. `app/review_downloads.py` prepara y registra las descargas por sesión. `app/technical_log.py` registra fallos técnicos en un archivo aparte.

## SQLite

`lots` identifica lotes. `pages` conserva archivo, página, huella y PNG. `records` vincula movimientos a esa evidencia y guarda el estado, la aprobación y la versión de la fila. `document_exceptions` conserva incidencias, `audit` conserva acciones y `excel_files` contiene el binario emitido asociado a su evento. El lanzador comprueba el esquema, las restricciones esperadas y el diario compatible. Las pruebas de desarrollo usan bases nuevas dentro de la copia.

## Materiales y movimientos

- Conserva cantidad, unidad y descripción documental. Aplica las unidades aprobadas de materiales unitarios cuando existe respaldo. Conserva la unidad reconocida para cabos, cuerdas, planzas y residuos. Un encabezado «Otros» se separa si existe evidencia en el código genérico o en la estructura de la celda. Se conserva la lectura original.
- El sistema coteja origen y destino, observaciones que identifican el recorrido y homologaciones del catálogo. Una contradicción sin resolución deja la ruta pendiente. El lugar de emisión y el destinatario pueden ser distintos de los extremos físicos.
- Una entrada suma en destino y una salida resta en origen. Un traslado entre patios tiene dos efectos de inventario y una sola fila documental. Los traslados directos y las rutas corroboradas sin patio mantienen su trazabilidad y no generan inventario de patio.
- El patio habitual contextualiza la revisión. Se declara por ID en `centros_patios.json` y exige evidencia para una relación confirmada. `centros_alias.json` conserva las variantes y su respaldo. Se mantiene la ruta respaldada por la guía cuando el contexto difiere.

## Excel histórico

| Orden | Encabezado |
| --- | --- |
| 1 | Fecha |
| 2 | Origen |
| 3 | Destino |
| 4 | Categoría |
| 5 | Material |
| 6 | GD |
| 7 | Cantidad |
| 8 | Transportista |
| 9 | Solicita |
| 10 | Obs |
| 11 | Precio lista |
| 12 | Ahorro |

**Cantidad** refleja la magnitud documental positiva. Los signos de inventario se calculan por separado. Un Excel de revisión contiene únicamente aprobados con cantidad válida. Si hay exclusiones o revisión pendiente, el archivo puede ser parcial. Se construye a partir de un corte de aprobaciones y conserva su contenido hasta actualizarlo. La descarga viaja por la sesión de Streamlit. La auditoría registra preparación, solicitud de descarga e incorporación como eventos diferentes. Los Excel archivados permanecen en la base.

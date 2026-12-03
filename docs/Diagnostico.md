# Logs y diagnóstico de soporte

## Log técnico

El lanzador registra UTC, nivel, operación, clase de excepción y, cuando existe, código numérico de SQLite o del sistema. El archivo vive junto a la SQLite en `datos-v10/logs/guias.log` por defecto. Si se selecciona otra carpeta de datos, se conserva la misma ubicación relativa. El log de la aplicación utiliza identificadores de operación fijos. Los mensajes de excepciones, nombres de operadores o de archivos, folios, texto OCR, rutas de archivos, consultas y credenciales quedan fuera de ese log.

| Nivel | Uso | Ejemplos |
| --- | --- | --- |
| INFO | Arranque completado del lanzador. | `inicio.servicio` |
| WARNING | Situación recuperable o respaldo parcial. | `ocr.rescate_celda`, `carga.documento`, `sqlite.ocupada` |
| ERROR | Fallo de OCR, preparación de archivos o persistencia. | `ocr.pagina`, `sqlite.guardar`, `excel.serializacion` |

Conserva un archivo activo y hasta tres archivos rotados de 2 MiB cada uno. Al alcanzar el límite, se reemplaza el más antiguo. La retención local depende del volumen y no elimina registros por edad. TI debe acordar plazo, custodia y eliminación de cualquier copia de soporte. Restringe el acceso a la carpeta de datos y a sus logs. Los registros y archivos rotados están excluidos de Git.

Si no se puede abrir el log, el diagnóstico técnico se envía a la consola por stderr. Si falla una escritura o una rotación posterior, se emite un aviso fijo en la consola. La operación de usuario puede continuar. El inicio también informa por consola si falta la base o ya hay una instancia. Los mensajes de bibliotecas de terceros y del entorno de ejecución pueden incluir detalles adicionales. Revisa su contenido antes de compartir cualquier captura de consola.

La auditoría de movimientos permanece en SQLite y conserva los detalles documentales y decisiones de los operadores. Usa el log técnico para el fallo y consulta la auditoría por separado cuando exista autorización. Una incidencia de datos puede requerir la evidencia de una página sin que haya un error técnico.

## Diagnóstico rápido

| Síntoma | Comprobación |
| --- | --- |
| Página local inaccesible | Confirma que la consola sigue abierta y que 8509 está disponible. Revisa `/_stcore/health` solo en loopback. Si falta la base, verifica `GUIAS_DATA_DIR` y aprovisiona una base nueva cuando corresponda. |
| `inicio.almacen_o_dependencias` o `sqlite.abrir` | Comprueba entorno, perfil, permisos, esquema y diario de la SQLite seleccionada. Si estás evaluando un respaldo, haz el diagnóstico en una restauración aislada. |
| `sqlite.ocupada` | Espera y recarga el lote antes de reintentar. Confirma que solo una instancia use esa base y que resida en disco local. |
| `carga.archivo` o `carga.renderizar_pagina` | Comprueba formato, tamaño, integridad del ZIP o PDF y si el original requiere contraseña. Revisa las páginas con incidencia. |
| `ocr.pagina` o `ocr.rescate_pagina` | Ejecuta `VerificarOCR` bajo la cuenta del servicio. Comprueba el idioma `es-ES` y la instalación de los motores y modelos fijados. Si ocurre solo en una guía, prueba primero con una copia sintética equivalente. |
| Excel parcial o sin archivo | Revisa aprobaciones con cantidad válida, alertas y páginas pendientes. Si hay `excel.serializacion` o `excel.preparar_revision`, revisa la versión de dependencias y reproduce con un lote ficticio. |
| El folio se encuentra y la página no abre | Comprueba que el resultado corresponde al lote, archivo y página esperados. Si el PNG no existe o la asociación es ambigua, el buscador conserva la información registrada y muestra el aviso. |

Para un caso de soporte anota versión, hora UTC, operación y código. Si necesitas adjuntar una guía o una captura con información operacional, usa el canal aprobado por TI.

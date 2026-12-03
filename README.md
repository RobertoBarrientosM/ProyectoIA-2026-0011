# Guías de Patios v1.0

**Área responsable:** Activos y Equipos de AquaChile. **Estado:** candidata local para revisión técnica de TI.

Guías de Patios ayuda a revisar guías de despacho escaneadas y preparar los movimientos de inventario de patio. Extrae los datos del documento, conserva la página que respalda cada lectura y permite que el encargado valide o corrija los movimientos antes de exportarlos. Los errores de lectura y las guías incompletas quedan visibles para revisión.

## Uso

**Cargar → Revisar Sí/No → Descargar Excel**

1. Escribe tu **Nombre**, selecciona tu **Patio** y carga archivos PDF, ZIP o imágenes. Se admiten lotes con entradas, salidas y traslados mezclados.
2. Revisa las páginas y los datos sugeridos. **Sí** aprueba la información validada. **No** muestra los campos precargados para corregirlos. Puedes dejar pendientes las filas que necesiten evidencia.
3. Descarga el Excel de **12 columnas**. El archivo de revisión incluye aprobados con cantidad válida e indica si la exportación es parcial.

En **Buscar guías**, escribe un folio o varios separados por punto y coma, guion con espacios o saltos de línea. La consulta conserva los ceros iniciales y localiza las páginas vinculadas al folio. El visor permite zoom de 50 % a 300 %, desplazamiento, ajuste y vista expandida. La consulta y el zoom usan la evidencia guardada. [Manual de usuario](docs/Manual.md)

## Tecnología y requisitos

Python, Streamlit, SQLite, PyMuPDF, openpyxl, Windows.Media.Ocr y RapidOCR con ONNX Runtime como rescate local. Se comprobó con Windows x64, CPython 3.12.0 x64, OCR de Windows en español de España (`es-ES`) y un navegador local. Las dependencias se fijan en `requirements-windows.lock.txt`. La carpeta requiere escritura para los datos generados y la instalación necesita acceso a un índice aprobado o a las ruedas correspondientes.

## Instalación y arranque

Desde la raíz de la entrega, en PowerShell:

```powershell
.\scripts\Guias-Patios.ps1 -Accion Instalar
.\scripts\Guias-Patios.ps1 -Accion VerificarOCR
$env:GUIAS_MODO = 'ensayo'
Remove-Item Env:GUIAS_PERFIL_DIR -ErrorAction SilentlyContinue
.\scripts\Guias-Patios.ps1 -Accion Inicializar
.\scripts\Guias-Patios.ps1 -Accion Arrancar
```

Abre [127.0.0.1:8509](http://127.0.0.1:8509). Detén el proceso con **Ctrl+C** en su consola. Para reiniciar, usa `Arrancar`. Usa `Inicializar` una vez por base local nueva. La base predeterminada es `datos-v10/guias.sqlite3` y el perfil ficticio está en `config/ejemplo/`. [Instalación, configuración y alternativa manual](docs/Instalacion.md) · [Catálogo y perfil operacional](docs/Categorias.md)

### Perfil operacional autorizado

TI entrega por su canal autorizado una carpeta externa con `perfil.json`, `categorias.json`, `centros.md`, `centros_alias.json` y `centros_patios.json`. La cuenta del servicio necesita lectura de esa carpeta. Conserva la configuración y las bases operacionales fuera del repositorio. Elige una SQLite propia del modo operacional dentro de la instalación local. Inicialízala una sola vez si es nueva.

```powershell
$env:GUIAS_MODO = 'operacional'
$env:GUIAS_PERFIL_DIR = 'C:\Ruta\Perfil-Autorizado'
$env:GUIAS_DATA_DIR = 'datos-operacionales'
.\scripts\Guias-Patios.ps1 -Accion Inicializar
.\scripts\Guias-Patios.ps1 -Accion Arrancar
```

La interfaz identifica el modo activo. El catálogo autorizado validado contiene **47 categorías**, incluida la residual **Otros**. El lanzador detiene la ejecución si el perfil operacional falta, está incompleto o corresponde al ejemplo. [Configuración, Travesaños y categoría residual](docs/Categorias.md)

## Código fuente y pruebas

| Ubicación | Contenido |
| --- | --- |
| `app/` | Python editable. `app/app.py` es el punto de entrada de Streamlit. `app/arrancar.py` comprueba y bloquea la instancia local antes de iniciarla. |
| `tests/` | Suite heredada, pruebas de logging, generadores de documentos ficticios y ensayo de tres sesiones. |
| `scripts/` | Instalación, arranque, OCR y pruebas mediante un script de PowerShell. |
| `config/ejemplo/` | Configuración y catálogos ficticios. |
| `docs/` | Manual de usuario, arquitectura, instalación, respaldos, diagnóstico y criterios de aceptación. |

Ejecuta `.\scripts\Guias-Patios.ps1 -Accion Pruebas`. Esta orden ejecuta las 106 pruebas, incluidas las de logging, perfiles y categorías. Para ensayar concurrencia local deja libre 8509 y usa `-Accion Sesiones`. [Arquitectura y módulos](docs/Arquitectura-y-reglas.md) · [Pruebas y criterios de entrega](docs/QA-y-entrega.md)

## Datos, respaldo y soporte

SQLite guarda lotes, movimientos, auditoría, incidencias, PNG de evidencia y Excel emitidos. Genera respaldos con la API de SQLite y verifica la restauración en aislamiento. El log técnico se escribe en `logs/guias.log` dentro del directorio de datos, con rotación por tamaño. La auditoría funcional permanece en SQLite. Ante un error, toma la hora UTC, el identificador de operación del log y la versión de la aplicación. [Respaldo y restauración](docs/Respaldo-y-restauracion.md) · [Logs y diagnóstico](docs/Diagnostico.md)

## Estado y próximos pasos de TI

- **Validación local.** Se comprobaron OCR, revisión, Excel, búsqueda, zoom, reinicio y concurrencia con sesiones independientes en un solo equipo. La restauración histórica de la candidata se probó anteriormente sobre una copia privada.
- **Limitaciones.** Nombre y Patio son datos declarados. Las guías ilegibles, las rutas ambiguas y las cantidades inválidas necesitan revisión. Una guía puede conservar sus metadatos aunque falte el PNG. El OCR interactivo verificado en Windows requiere nueva validación bajo la identidad corporativa del proceso.
- **Objetivo corporativo.** Usar el mismo flujo operativo en infraestructura y repositorio privados autorizados. TI debe resolver licencias, identidad, permisos, almacenamiento, custodia documental y el piloto desde computadores físicos distintos. El paquete se mantiene en loopback y la publicación requiere autorización. [Historial](CHANGELOG.md) · [Licencias](LICENCIAS.md) · [Decisiones pendientes](docs/QA-y-entrega.md)

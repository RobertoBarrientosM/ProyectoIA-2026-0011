# Instalación y configuración en Windows

## Preparación

Valida CPython 3.12 de 64 bits y Windows OCR en español de España con la cuenta que ejecutará la aplicación. Se ensayó con CPython 3.12.0 en un Windows x64. Para el entorno corporativo, elige una revisión de Python con soporte y repite las pruebas en la imagen de TI. Usa almacenamiento local con permisos acordes al uso. [OCR de Windows](https://learn.microsoft.com/en-us/uwp/api/windows.media.ocr#remarks)

## Instalación reproducible

Desde la raíz del paquete:

```powershell
.\scripts\Guias-Patios.ps1 -Accion Instalar
.\scripts\Guias-Patios.ps1 -Accion VerificarOCR
.\scripts\Guias-Patios.ps1 -Accion Inicializar
$env:GUIAS_MODO = 'ensayo'
.\scripts\Guias-Patios.ps1 -Accion Arrancar
```

`Instalar` comprueba la versión de Python, crea `.venv`, instala ruedas de `requirements-windows.lock.txt` y comprueba dependencias con `pip check`. Si hay varios Python o el comando abre Microsoft Store, pasa `-Python` con la ruta del CPython aprobado. Todas las acciones admiten `-Entorno` para indicar un entorno alternativo. `VerificarOCR` usa una imagen ficticia y debe reconocer «Prueba de patio 27».

Si TI restringe la ejecución de scripts, ejecuta las órdenes equivalentes desde la raíz:

```powershell
$Python = (Get-Command python.exe -ErrorAction Stop).Source
& $Python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --only-binary=:all: -r requirements-windows.lock.txt
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -B -X utf8 app\verificar_ocr.py
.\.venv\Scripts\python.exe -B -X utf8 app\inicializar.py
$env:GUIAS_MODO = 'ensayo'
.\.venv\Scripts\python.exe -B -X utf8 app\arrancar.py
```

En una red restringida, prepara las ruedas en un Windows compatible con `pip download --only-binary=:all: -r requirements-windows.lock.txt -d ruedas` desde un índice autorizado. Instala con `pip install --no-index --find-links ruedas --only-binary=:all: -r requirements-windows.lock.txt`. Conserva la procedencia y huellas en el canal de TI. Los modelos de rescate se cargan desde la instalación local de RapidOCR. El componente de idioma de Windows se aprovisiona aparte.

## Ejecución

Abre [127.0.0.1:8509](http://127.0.0.1:8509). Para detener, evita una carga en curso y usa **Ctrl+C** en la consola que inició esta instancia. Para reiniciar basta `Arrancar`. El lanzador protege la base contra arranques duplicados y recupera el estado de los lotes interrumpidos. `Inicializar` crea una base vacía una sola vez y rechaza reutilizar un archivo existente.

## Configuración y perfiles

| Ruta o variable | Uso |
| --- | --- |
| `.streamlit/config.toml` | Parámetros locales, loopback, límite de carga y ocultación del detalle de errores inesperados en el navegador. |
| `GUIAS_DATA_DIR` | Carpeta de datos dentro de la entrega. Por defecto, `datos-v10`. Define `$env:GUIAS_DATA_DIR = 'datos-piloto'` para un ensayo independiente antes de inicializar y arrancar. |
| `config/ejemplo/` | Perfil ficticio con seis centros, identificadores de ejemplo y categorías de ensayo. Permite instalar y ejecutar las pruebas distribuidas sin catálogos corporativos. |
| `GUIAS_MODO` | Selección explícita de `ensayo` u `operacional` para arrancar. |
| `GUIAS_PERFIL_DIR` | Carpeta absoluta del perfil autorizado en modo operacional. El modo ensayo usa el ejemplo incluido. |
| `catalogo.csv` en la carpeta de datos | Catálogo opcional de unidades con cabeceras `Material,Unidad`. |

Para configurar un entorno autorizado, TI suministra fuera de Git los archivos `perfil.json`, `categorias.json`, `centros.md`, `centros_alias.json` y `centros_patios.json`. Si falta una configuración necesaria, corrige el perfil antes de procesar documentos. La huella de `centros.md` que declara `perfil.json` se calcula sobre sus bytes exactos. Mantén el catálogo de la entrega para ejecutar la suite pública. [Catálogo y activación del perfil](Categorias.md)

SQLite opera en disco local con diario DELETE. La candidata rechaza WAL. Antes de usar históricos, prueba una restauración aislada y verifica integridad y recuentos. [Respaldo y restauración](Respaldo-y-restauracion.md)

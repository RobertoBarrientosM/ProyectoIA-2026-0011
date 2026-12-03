# Catálogo de categorías y perfiles

La instalación anterior abría el catálogo de ejemplo si no encontraba el directorio privado. El ejemplo contiene 10 categorías. Los catálogos operacionales de v0.9.2 y v0.8.2 coinciden y contienen 46 familias activas y la categoría residual **Otros**. La instalación corregida exige indicar el modo antes de arrancar y muestra el perfil activo en la interfaz.

## Activación

En PowerShell, usa una de estas configuraciones antes de iniciar:

```powershell
# Ensayo con documentos ficticios
$env:GUIAS_MODO = 'ensayo'
Remove-Item Env:GUIAS_PERFIL_DIR -ErrorAction SilentlyContinue

# Operación con un perfil autorizado
$env:GUIAS_MODO = 'operacional'
$env:GUIAS_PERFIL_DIR = 'C:\Ruta\Perfil-Autorizado'
```

El modo operacional requiere una carpeta absoluta suministrada por TI. La carpeta debe contener `perfil.json`, `categorias.json`, `centros.md`, `centros_alias.json` y `centros_patios.json`. Si falta un archivo, el perfil es inválido o se intenta usar el ejemplo, el arranque se detiene. La aplicación lee esta configuración y mantiene los perfiles y datos reales fuera del paquete y de Git.

## Clasificación, revisión y Excel

- **Travesaños** es una categoría operacional. El catálogo reconoce descripciones como «Travesaño» y «Yugo». Se conserva la descripción documental y se respeta la unidad que corresponda a la línea.
- **Otros** es residual. Se usa para una línea identificada que cumple los criterios residuales del catálogo y carece de una familia específica aplicable. El prefijo documental «Otros» se trata por separado. Por ejemplo, «Otros Travesaño» con código genérico puede normalizarse a «Travesaño» y clasificarse en **Travesaños**. Una descripción legítima que contiene «Otros» se conserva.
- **Por clasificar** es un estado de revisión para una familia sin resolución. Si el material es identificable y el catálogo no tiene una familia específica aplicable, selecciona **Otros** en **No** y marca **Confirmo la categoría Otros** para esa fila. Pulsa **Sí** para registrar el cotejo. Si el movimiento sigue indeterminado, revisa el origen y el destino por separado. Las categorías específicas, los materiales ambiguos y las descripciones desconocidas se conservan con su propio tratamiento.

Extracción, opciones de revisión y validación manual consultan el mismo catálogo activo. SQLite conserva la categoría que quedó registrada junto al movimiento y Excel la usa en la cuarta columna. Cambiar el perfil modifica las opciones y el procesamiento posterior. Las aprobaciones previas, los nombres de material y las categorías históricas requieren su propia revisión si alguna vez se autoriza corregirlos.

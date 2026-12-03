param(
    [Parameter(Mandatory)]
    [ValidateSet('Instalar','Inicializar','Arrancar','VerificarOCR','Pruebas','Sesiones')]
    [string]$Accion,

    [string]$Python,
    [string]$Entorno
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
if (-not $Entorno) { $Entorno = Join-Path $root '.venv' }
$envPath = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Entorno)
$venvPython = Join-Path $envPath 'Scripts\python.exe'
$originalPythonPath = $env:PYTHONPATH
$originalMode = $env:GUIAS_MODO
$originalProfile = $env:GUIAS_PERFIL_DIR
Push-Location -LiteralPath $root
try {
    if ($Accion -eq 'Instalar') {
        if (-not $Python) { $Python = (Get-Command python.exe -ErrorAction Stop).Source }
        & $Python -B -c "import struct, sys; print(sys.version); sys.exit(0 if sys.version_info[:2] == (3, 12) and struct.calcsize('P') == 8 else 'Usa CPython 3.12 de 64 bits')"
        if ($LASTEXITCODE) { exit $LASTEXITCODE }
        & $Python -B -m venv $envPath
        if ($LASTEXITCODE) { exit $LASTEXITCODE }
        & $venvPython -B -m pip install --only-binary=:all: -r requirements-windows.lock.txt
        if ($LASTEXITCODE) { exit $LASTEXITCODE }
        & $venvPython -B -m pip check
        exit $LASTEXITCODE
    }

    if (-not (Test-Path -LiteralPath $venvPython -PathType Leaf)) {
        throw 'Ejecuta Instalar primero o indica la ruta del entorno validado con -Entorno.'
    }
    $env:PYTHONPATH = (Join-Path $root 'app') + [IO.Path]::PathSeparator + (Join-Path $root 'tests')
    if ($Accion -in 'Pruebas','Sesiones') {
        $env:GUIAS_MODO = 'ensayo'
        $env:GUIAS_PERFIL_DIR = $null
    }
    switch ($Accion) {
        'Inicializar' { & $venvPython -B -X utf8 app\inicializar.py }
        'Arrancar' { & $venvPython -B -X utf8 app\arrancar.py }
        'VerificarOCR' { & $venvPython -B -X utf8 app\verificar_ocr.py }
        'Pruebas' { & $venvPython -B -X utf8 -m unittest discover -s tests -v }
        'Sesiones' { & $venvPython -B -X utf8 tests\prueba_sesiones_v09.py }
    }
    exit $LASTEXITCODE
} finally {
    $env:PYTHONPATH = $originalPythonPath
    $env:GUIAS_MODO = $originalMode
    $env:GUIAS_PERFIL_DIR = $originalProfile
    Pop-Location
}

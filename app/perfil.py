"""Select the explicit deployment profile, with a demo default for Python tests."""
import json
import os
from pathlib import Path

from local_data import ROOT

EXAMPLE = ROOT / "config" / "ejemplo"
PROFILE_FILES = ("perfil.json", "categorias.json", "centros.md",
                 "centros_alias.json", "centros_patios.json")


class ProfileError(ValueError):
    """Configuration cannot be used as the requested profile."""


def select_profile(mode, directory):
    mode = "ensayo" if mode is None else mode.strip().lower()
    if mode == "ensayo" and not directory:
        return mode, EXAMPLE
    if mode == "ensayo":
        raise ProfileError("Quita GUIAS_PERFIL_DIR para usar el modo ensayo.")
    if mode != "operacional":
        raise ProfileError("GUIAS_MODO debe ser ensayo u operacional.")
    path = Path(directory or "")
    if not directory or not path.is_absolute():
        raise ProfileError("Indica una carpeta absoluta autorizada en GUIAS_PERFIL_DIR.")
    path = path.resolve()
    if path == EXAMPLE.resolve():
        raise ProfileError("El perfil de ejemplo solo está disponible en modo ensayo.")
    if not all((path / name).is_file() for name in PROFILE_FILES):
        raise ProfileError("El perfil operacional está incompleto. Revisa los cinco archivos requeridos.")
    return mode, path


MODE, PROFILE = select_profile(os.environ.get("GUIAS_MODO"), os.environ.get("GUIAS_PERFIL_DIR"))
SETTINGS = json.loads((PROFILE / "perfil.json").read_text(encoding="utf-8-sig"))
ISSUER = SETTINGS["emisor"]
PROVIDER = SETTINGS["proveedor"]

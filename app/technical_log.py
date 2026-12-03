"""Bounded, data-minimized diagnostics for the local process."""
import logging
from logging.handlers import RotatingFileHandler
import sys
from time import gmtime


logger = logging.getLogger("guias_patios.soporte")
logger.setLevel(logging.INFO)
logger.propagate = False
logger.addHandler(logging.NullHandler())

MAX_BYTES = 2 * 1024 * 1024
BACKUP_COUNT = 3


class SupportFileHandler(RotatingFileHandler):
    _reported_write_failure = False

    def handleError(self, record):
        # A write or rotation failure must neither interrupt processing nor expose record data.
        if not self._reported_write_failure:
            self._reported_write_failure = True
            print("WARNING soporte.archivo_no_escribible", file=sys.stderr)


def configure(data_directory):
    folder = data_directory / "logs"
    path = folder / "guias.log"
    formatter = logging.Formatter("%(asctime)sZ %(levelname)s %(message)s", "%Y-%m-%dT%H:%M:%S")
    formatter.converter = gmtime
    if any(not isinstance(handler, logging.NullHandler) for handler in logger.handlers):
        return
    try:
        if folder.resolve() != folder:
            raise ValueError("Directorio de log redirigido")
        folder.mkdir(exist_ok=True)
        for target in (path, *(folder / f"guias.log.{number}" for number in range(1, BACKUP_COUNT + 1))):
            if target.resolve() != target or (target.exists() and target.stat().st_nlink != 1):
                raise ValueError("Archivo de log redirigido")
        handler = SupportFileHandler(path, maxBytes=MAX_BYTES, backupCount=BACKUP_COUNT, encoding="utf-8")
    except (OSError, RuntimeError, ValueError) as exc:
        handler = logging.StreamHandler()
        handler.setFormatter(formatter)
        logger.addHandler(handler)
        failure(logging.WARNING, "soporte.archivo_no_disponible", exc)
        return
    handler.setFormatter(formatter)
    logger.addHandler(handler)


def failure(level, operation, error):
    # Only call with fixed operation identifiers. Exception messages can contain document data.
    code = getattr(error, "sqlite_errorcode", None)
    if not isinstance(code, int):
        code = getattr(error, "winerror", None)
    if not isinstance(code, int):
        code = getattr(error, "errno", None)
    logger.log(level, "%s tipo=%s codigo=%s", operation, type(error).__name__,
               code if isinstance(code, int) else "-")

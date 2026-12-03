"""Persist each page atomically as the lot is processed."""
import hashlib
import logging
import sqlite3
import re
from pathlib import PurePosixPath
from zipfile import BadZipFile

from engine import MAX_BYTES, RapidOCRRescue, WindowsOCR, documents, page_inputs
from extract import extract_page, reliable_digital_page
from technical_log import failure, logger
from store import new_lot, save_page, event, finish_lot, register_document_exception


def process(db, name, data, actor, selection=None, ocr=None):
    return process_uploads(db, [(name, data)], actor, selection, ocr)


def unique_documents(db, lot, uploads, actor, stats):
    inputs, digests, names = set(), set(), set()
    expanded_bytes = 0
    for name, data in uploads:
        digest = hashlib.sha256(data).hexdigest()
        if digest in inputs:
            stats["duplicados_omitidos"] += 1
            event(db, lot, "archivo_repetido_omitido", actor, source=name, after={"sha256": digest})
            continue
        inputs.add(digest)
        try:
            for original, payload in documents(name, data):
                digest = hashlib.sha256(payload).hexdigest()
                if digest in digests:
                    stats["duplicados_omitidos"] += 1
                    event(db, lot, "archivo_repetido_omitido", actor, source=original,
                          after={"carga": name, "sha256": digest})
                    continue
                if len(digests) >= 500 or expanded_bytes + len(payload) > MAX_BYTES:
                    raise OverflowError("El lote supera 500 documentos o 200 MB expandidos")
                digests.add(digest)
                expanded_bytes += len(payload)
                source = original
                path = PurePosixPath(original)
                serial = 2
                while source.casefold() in names:
                    source = str(path.with_name(f"{path.stem} ({serial}){path.suffix}"))
                    serial += 1
                names.add(source.casefold())
                stats["documentos"] += 1
                event(db, lot, "documento_de_carga", actor, source=source,
                      after={"carga": name, "archivo_original": original, "sha256": digest})
                yield source, payload, digest
        except (ValueError, RuntimeError, OSError, BadZipFile, NotImplementedError) as exc:
            failure(logging.WARNING, "carga.archivo", exc)
            stats["errores_de_archivo"] += 1
            event(db, lot, "error", actor, source=name, after=str(exc))
            register_document_exception(db, lot, name, actor, str(exc))


def process_uploads(db, uploads, actor, selection=None, ocr=None):
    uploads = list(uploads)
    if not uploads:
        raise ValueError("Selecciona al menos un archivo")
    name = uploads[0][0]
    if len(uploads) > 1:
        name = f"{name} y {len(uploads) - 1} más"
    hashes = [hashlib.sha256(data).digest() for _, data in uploads]
    digest = hashes[0].hex() if len(hashes) == 1 else hashlib.sha256(b"".join(hashes)).hexdigest()
    lot = new_lot(db, name, digest, actor)
    stats = {"archivos_seleccionados": len(uploads), "documentos": 0, "duplicados_omitidos": 0,
             "errores_de_archivo": 0}
    errors = total = 0
    interrupted = False
    rescue = None
    use_rescue = ocr is None and RapidOCRRescue.available()

    def read_emission(preview, bounds):
        nonlocal rescue, use_rescue
        if not use_rescue:
            return None
        try:
            rescue = rescue or RapidOCRRescue()
            return rescue.read_document_cell(preview, bounds)
        except (OSError, RuntimeError, ValueError, ImportError) as exc:
            failure(logging.WARNING, "ocr.rescate_celda", exc)
            use_rescue = False
            return None

    try:
        for source, payload, digest in unique_documents(db, lot, uploads, actor, stats):
            document_pages = 0
            try:
                for page, png, digital in page_inputs(source, payload, selection, report_page_errors=True):
                    if total >= 500:
                        raise OverflowError("El lote supera 500 páginas")
                    total += 1
                    document_pages += 1
                    if png is None:
                        logger.warning("carga.renderizar_pagina")
                        errors += 1
                        note = f"No se pudo leer la página {page}: {digital}"
                        save_page(db, lot, source, page, digest, None, [], note, actor)
                        event(db, lot, "error", actor, source=source, page=page, after=note)
                        continue
                    candidates = []
                    try:
                        direct = digital_reading(db, lot, digital, source, page, actor, candidates)
                        if direct:
                            rows, note = direct
                            preview = png
                        else:
                            ocr = ocr or WindowsOCR()
                            lines, preview = ocr.read_page(png)
                            rows, note = interpret(ocr, lines, preview, source, page, read_emission)
                        if not direct and not rows and use_rescue:
                            try:
                                rescue = rescue or RapidOCRRescue()
                                recovered, rescue_note = interpret(rescue, rescue.recognize(preview),
                                                                   preview, source, page)
                                original_gd = re.search(r"GD leída: (\d+)", note)
                                if recovered and (not original_gd or recovered[0]["gd"] == original_gd[1]):
                                    rows = [row | {"ocr_source": "RapidOCR"} for row in recovered]
                                    event(db, lot, "ocr_de_rescate", actor, source=source, page=page,
                                          before=note, after={"lectura": rescue_note, "filas": len(rows)})
                                    note = rescue_note
                            except Exception as exc:
                                failure(logging.WARNING, "ocr.rescate_pagina", exc)
                                if rescue is None:
                                    use_rescue = False
                                event(db, lot, "ocr_de_rescate_error", actor, source=source, page=page,
                                      after=str(exc))
                    except Exception as exc:
                        failure(logging.ERROR, "ocr.pagina", exc)
                        errors += 1
                        rows, preview, note = [], png, f"Error OCR: {exc}"
                        event(db, lot, "error", actor, source=source, page=page, after=note)
                    if candidates:
                        # Retain the complete digital proposal when OCR recovered nothing.
                        # Competing readings must be reconciled against the image.
                        if not rows:
                            rows = [r | {"ocr_source": "PDF digital por verificar"} for r in candidates]
                            note += " | Estructura incompleta: filas del texto digital por cotejar"
                        else:
                            def signature(row):
                                return tuple(row.get(key) for key in ("code", "desc", "signed", "unit"))
                            if [signature(r) for r in candidates] != [signature(r) for r in rows]:
                                event(db, lot, "filas_ocr_por_conciliar", actor, source=source, page=page,
                                      after={"filas": rows})
                                # A common ordered sequence of distinct item codes anchors missing PDF rows.
                                digital_codes = [r.get("code") for r in candidates]
                                ocr_by_code = {r.get("code"): r for r in rows}
                                if (all(digital_codes) and len(digital_codes) == len(set(digital_codes))
                                        and len(ocr_by_code) == len(rows) and len(candidates) > len(rows)
                                        and [c for c in digital_codes if c in ocr_by_code] == list(ocr_by_code)):
                                    rows = [(ocr_by_code.get(r["code"]) or r | {"ocr_source": "PDF digital por verificar"})
                                            | {"i": idx} for idx, r in enumerate(candidates, 1)]
                                note += " | Estructura incompleta: cotejar filas de texto digital y OCR"
                    save_page(db, lot, source, page, digest, preview, rows, note, actor)
                if not document_pages and selection is None:
                    raise ValueError("El documento no entregó páginas para revisar")
            except (ValueError, RuntimeError, OSError) as exc:
                failure(logging.WARNING, "carga.documento", exc)
                errors += 1
                event(db, lot, "error", actor, source=source, after=str(exc))
                register_document_exception(db, lot, source, actor, str(exc))
        if not total and not (errors or stats["errores_de_archivo"]):
            raise ValueError("No se encontraron páginas compatibles")
    except Exception as exc:
        failure(logging.ERROR, "sqlite.procesamiento" if isinstance(exc, sqlite3.Error) else "carga.lote", exc)
        errors += 1
        event(db, lot, "error", actor, source=name, after=str(exc))
        register_document_exception(db, lot, name, actor, str(exc))
    except BaseException:
        interrupted = True
        errors += 1
        raise
    finally:
        # A page counter includes the in-flight page, which may not have committed.
        saved = db.execute("SELECT count(*) FROM pages WHERE lot=?", (lot,)).fetchone()[0]
        if interrupted:
            event(db, lot, "procesamiento_interrumpido", actor, after={"páginas_conservadas": saved})
            register_document_exception(db, lot, "Procesamiento del lote", actor,
                                        "Carga interrumpida. Coteja el lote con el original.")
        event(db, lot, "resumen_de_carga", actor, after=stats | {"páginas": saved})
        finish_lot(db, lot, saved, errors + stats["errores_de_archivo"], actor, interrupted=interrupted)
    return lot


def digital_reading(db, lot, lines, source, page, actor, candidates):
    if not lines:
        return None
    try:
        rows, note = extract_page(lines, source, page, digital=True)
        if reliable_digital_page(lines, rows):
            event(db, lot, "lectura_pdf_digital", actor, source=source, page=page,
                  after={"lectura": note, "filas": len(rows),
                         "texto": [" ".join(word[0] for word in line) for line in lines]})
            return [row | {"ocr_source": "PDF digital"} for row in rows], note
        candidates.extend(rows)
        evidence = {"lectura": note, "filas": rows}
    except (ValueError, TypeError, IndexError) as exc:
        evidence = {"motivo": str(exc)}
    event(db, lot, "texto_pdf_no_verificado", actor, source=source, page=page,
          after=evidence | {"texto": [" ".join(word[0] for word in line) for line in lines]})
    return None


def interpret(ocr, lines, preview, source, page, read_emission=None):
    read_cell = getattr(ocr, "read_cell", None)
    read_region = getattr(ocr, "read_region", None)
    return extract_page(
        lines, source, page,
        read_cell=(lambda bounds: read_cell(preview, bounds)) if read_cell else None,
        read_region=(lambda bounds: read_region(preview, bounds)) if read_region else None,
        read_emission=(lambda bounds: read_emission(preview, bounds)) if read_emission else None,
    )

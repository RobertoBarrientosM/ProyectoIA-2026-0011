"""Local ZIP/PDF/image input and interchangeable OCR."""
from io import BytesIO
from importlib.util import find_spec
from pathlib import Path, PurePosixPath
from zipfile import ZipFile

import pymupdf
from PIL import Image, ImageDraw, ImageOps

MAX_BYTES = 200 * 1024 * 1024
FORMATS = {".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp", ".bmp"}


def documents(name, data):
    if len(data) > MAX_BYTES:
        raise ValueError("El archivo supera 200 MB")
    suffix = PurePosixPath(name).suffix.lower()
    if suffix != ".zip":
        if suffix not in FORMATS:
            raise ValueError("Formato no admitido")
        yield name, data
        return
    with ZipFile(BytesIO(data)) as archive:
        entries = [e for e in archive.infolist() if not e.is_dir()]
        if len(entries) > 500 or sum(e.file_size for e in entries) > MAX_BYTES:
            raise ValueError("El ZIP supera los límites de archivos o tamaño expandido")
        found = False
        for entry in entries:
            path = PurePosixPath(entry.filename.replace(chr(92), "/"))
            if path.suffix.lower() not in FORMATS or path.parts[0] == "__MACOSX":
                continue
            found = True
            yield str(path), archive.read(entry)
        if not found:
            raise ValueError("El ZIP no contiene documentos compatibles")


def pages(name, data, selection=None):
    for number, png, _ in page_inputs(name, data, selection):
        yield number, png


def digital_lines(page, scale):
    """Read visible PDF words in the same coordinate system as the preview."""
    if page.rotation or any(span["type"] == 3 for span in page.get_texttrace()):
        return []
    if any(pymupdf.Rect(info["bbox"]).get_area() > page.rect.get_area() * .5
           for info in page.get_image_info()):
        return []
    lines = {}
    for x0, y0, x1, y1, text, block, line, _ in page.get_text("words"):
        if len(text) > 80 and text.isdigit():
            continue
        if ("\ufffd" in text or not all(c.isprintable() for c in text)
                or x0 < 0 or y0 < 0 or x1 > page.rect.width + 1 or y1 > page.rect.height + 1):
            return []
        lines.setdefault((block, line), []).append((text, x0 * scale, y0 * scale,
                                                   (x1 - x0) * scale, (y1 - y0) * scale))
    return [sorted(words, key=lambda word: word[1]) for words in lines.values()]


def page_inputs(name, data, selection=None, *, report_page_errors=False):
    """Yield page number, PNG and words. In report mode, a failed page has no PNG and an error message."""
    pdf = PurePosixPath(name).suffix.lower() == ".pdf"
    document = pymupdf.open(stream=data, filetype="pdf") if pdf else Image.open(BytesIO(data))
    with document:
        if pdf and document.needs_pass:
            raise ValueError("PDF protegido con contraseña")
        count = len(document) if pdf else getattr(document, "n_frames", 1)
        for index in range(count):
            number = index + 1
            if selection is not None and number not in selection:
                continue
            try:
                if pdf:
                    page = document[index]
                    zoom = min(170 / 72, 2500 / max(page.rect.width, page.rect.height))
                    pixels = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), colorspace=pymupdf.csGRAY)
                    payload = pixels.tobytes("png")
                    try:
                        words = digital_lines(page, zoom)
                    except (ValueError, RuntimeError):
                        words = []
                else:
                    document.seek(index)
                    image = ImageOps.exif_transpose(document).convert("L")
                    image.thumbnail((2500, 2500))
                    buffer = BytesIO()
                    image.save(buffer, "PNG")
                    payload, words = buffer.getvalue(), []
            except (ValueError, RuntimeError, OSError, EOFError) as exc:
                if not report_page_errors:
                    raise
                yield number, None, str(exc)
                continue
            yield number, payload, words


class WindowsOCR:
    def __init__(self):
        from winrt.windows.globalization import Language
        from winrt.windows.media.ocr import OcrEngine

        self.engine = OcrEngine.try_create_from_language(Language("es-ES"))
        if self.engine is None:
            raise RuntimeError("Instala el reconocimiento de texto español (España) de Windows")

    def recognize(self, png):
        from winrt.windows.graphics.imaging import BitmapDecoder
        from winrt.windows.storage.streams import DataWriter, InMemoryRandomAccessStream

        with InMemoryRandomAccessStream() as stream:
            writer = DataWriter(stream)
            writer.write_bytes(png)
            writer.store_async().get()
            writer.detach_stream()
            stream.seek(0)
            decoder = BitmapDecoder.create_async(stream).get()
            bitmap = decoder.get_software_bitmap_async().get()
            try:
                result = self.engine.recognize_async(bitmap).get()
            finally:
                bitmap.close()
        return [[(w.text, w.bounding_rect.x, w.bounding_rect.y,
                  w.bounding_rect.width, w.bounding_rect.height)
                 for w in line.words] for line in result.lines]

    def read_page(self, png):
        lines = self.recognize(png)
        if sum(map(len, lines)) >= 20:
            return lines, png
        best = (lines, png)
        with Image.open(BytesIO(png)) as image:
            for angle in (-90, 90, 180):
                rotated = BytesIO()
                image.rotate(angle, expand=True).save(rotated, "PNG")
                candidate = self.recognize(rotated.getvalue())
                if sum(map(len, candidate)) > sum(map(len, best[0])):
                    best = (candidate, rotated.getvalue())
        return best

    def read_region(self, png, bounds):
        left, top, right, bottom = (round(v) for v in bounds)
        if right <= left or bottom <= top:
            return []
        with Image.open(BytesIO(png)) as image:
            cell = image.crop((left, top, right, bottom)).convert("L")
            cell = ImageOps.autocontrast(cell)
            # Mask vertical table rules close to a crop edge. Their full-height
            # stroke can otherwise be recognized as an extra numeral.
            pen = ImageDraw.Draw(cell)
            for x in range(cell.width):
                if min(x, cell.width - 1 - x) < cell.width * .25:
                    if sum(cell.getpixel((x, y)) < 100 for y in range(cell.height)) >= cell.height * .85:
                        pen.line((x, 0, x, cell.height - 1), fill=255)
            scale = min(3, 2400 / max(cell.size))
            cell = cell.resize((round(cell.width * scale), round(cell.height * scale)), Image.Resampling.LANCZOS)
            cell = ImageOps.expand(cell, border=18, fill=255)
            buffer = BytesIO()
            cell.save(buffer, "PNG")
        lines = self.recognize(buffer.getvalue())
        return [[(text, left + (x - 18) / scale, top + (y - 18) / scale, w / scale, h / scale)
                 for text, x, y, w, h in line] for line in lines]

    def read_cell(self, png, bounds):
        lines = self.read_region(png, bounds)
        return " ".join(word[0] for line in lines for word in line).strip() or None


class RapidOCRRescue(WindowsOCR):
    """Use the bundled PP-OCR weights locally. Missing weights are never downloaded."""

    @classmethod
    def available(cls):
        return find_spec("rapidocr") is not None

    def __init__(self):
        from rapidocr import RapidOCR
        import rapidocr

        models = Path(rapidocr.__file__).with_name("models")
        detector = models / "PP-OCRv6_det_small.onnx"
        recognizer = models / "PP-OCRv6_rec_small.onnx"
        if not (detector.is_file() and recognizer.is_file()):
            raise RuntimeError("Faltan los modelos locales de OCR de rescate.")
        self.engine = RapidOCR(params={
            "Global.use_cls": False,
            "Det.model_path": str(detector),
            "Rec.model_path": str(recognizer),
            "EngineConfig.onnxruntime.intra_op_num_threads": 4,
            "EngineConfig.onnxruntime.inter_op_num_threads": 1,
        })

    def read_document_cell(self, png, bounds):
        """Re-read a single, explicitly located document cell with the local model."""
        with Image.open(BytesIO(png)) as image:
            crop = ImageOps.autocontrast(image.crop(tuple(round(v) for v in bounds)).convert("L"))
            tile = crop.convert("RGB").resize((crop.width*3, crop.height*3), Image.Resampling.LANCZOS)
            buffer = BytesIO()
            ImageOps.expand(tile, border=18, fill="white").save(buffer, "PNG")
        return " ".join(word[0] for line in self.recognize(buffer.getvalue()) for word in line) or None

    @staticmethod
    def word(text, box):
        xs, ys = zip(*box)
        return text, min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)

    def recognize(self, png):
        result = self.engine(png, return_word_box=True)
        if result.boxes is None:
            return []
        lines = []
        for index, (text, box) in enumerate(zip(result.txts, result.boxes)):
            word_boxes = result.word_results[index] if result.word_results else ()
            words = [self.word(token, quad) for token, _, quad in word_boxes if quad is not None]
            lines.append(words or [self.word(text, box)])
        return lines

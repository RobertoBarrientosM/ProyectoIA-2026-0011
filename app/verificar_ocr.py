"""Check es-ES by recognizing a generated image on this host."""
from io import BytesIO
from PIL import Image, ImageDraw, ImageFont
from winrt.windows.media.ocr import OcrEngine
from engine import WindowsOCR

def check():
    image = Image.new("RGB", (780, 120), "white")
    ImageDraw.Draw(image).text((20, 20), "Prueba de patio 27",
                               font=ImageFont.truetype("arial.ttf", 48), fill="black")
    buffer = BytesIO()
    image.save(buffer, "PNG")
    lines = WindowsOCR().recognize(buffer.getvalue())
    reading = " ".join(w[0] for line in lines for w in line)
    if reading.casefold() != "prueba de patio 27":
        raise RuntimeError(f"La lectura de control difiere: {reading}")
    return [lang.language_tag for lang in OcrEngine.available_recognizer_languages], reading

if __name__ == "__main__":
    print(check())

"""LiteParse adapter on a real (tiny, generated) PDF. Skipped without liteparse."""

import pytest

pytest.importorskip("liteparse")

from india_graph.documents import LiteParseParser


def _pdf(text: str) -> bytes:
    """A minimal one-page PDF with a native text layer (Helvetica)."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
         b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>"),
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, obj in enumerate(objs, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def test_liteparse_reads_native_text_layer_as_non_ocr_page():
    pages = LiteParseParser(ocr_enabled=False).parse(_pdf("Final dividend of Rs 10 per share"))
    assert len(pages) == 1
    assert pages[0].page == 1
    assert "Final dividend of Rs 10 per share" in pages[0].text
    assert pages[0].ocr is False


def test_liteparse_flags_scanned_page_text_as_ocr():
    """An image-only page is OCR'd, and the adapter marks it ocr=True (-> INFERRED)."""
    import io
    import shutil

    pil = pytest.importorskip("PIL.Image")
    draw_mod = pytest.importorskip("PIL.ImageDraw")
    if not shutil.which("tesseract"):
        pytest.skip("tesseract not installed")
    img = pil.new("RGB", (1700, 400), "white")
    try:
        from PIL import ImageFont
        font = ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial.ttf", 72)
    except OSError:
        font = None
    draw_mod.Draw(img).text((60, 140), "Final dividend of Rs 10 per share", fill="black", font=font)
    buf = io.BytesIO()
    img.save(buf, "PDF", resolution=150)

    [page] = LiteParseParser(ocr_backend="tesseract").parse(buf.getvalue())
    assert page.ocr is True
    assert "dividend" in page.text.lower()

"""Read a document into a layout-aware representation.

Both machine-readable PDFs and scans end up as the same structure — a list of
*cells* (a run of words with a bounding box) grouped into visual *rows* — so every
downstream step is indifferent to how the text was obtained.

  text PDF   -> pdfplumber word boxes (pure Python)            -> cells
  scan/image -> render (pdfium) -> clean-up -> local OCR engine -> cells

Local OCR providers are tried in order; whichever is installed is used:
  1. RapidOCR (ONNX)            – Linux / Docker / most machines
  2. Windows.Media.Ocr (WinRT)  – built into Windows 10/11, no extra binaries
  3. Tesseract CLI              – if on PATH
When Claude is configured the original file is also sent to Claude, which reads
scans natively; local OCR then serves as the grounding / fallback reader.
"""
from __future__ import annotations

import io
import logging
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field

log = logging.getLogger("ledgerly.document")

IMAGE_EXT = (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp")


@dataclass
class Cell:
    text: str
    x0: float
    y0: float
    x1: float
    y1: float
    page: int = 0
    conf: float = 1.0

    @property
    def yc(self) -> float:
        return (self.y0 + self.y1) / 2

    @property
    def h(self) -> float:
        return max(self.y1 - self.y0, 1.0)


@dataclass
class Document:
    kind: str                      # "text-pdf" | "scanned-pdf" | "image"
    pages: int
    cells: list[Cell]
    rows: list[list[Cell]] = field(default_factory=list)
    page_height: float = 842.0
    page_width: float = 595.0
    ocr_used: bool = False
    ocr_engine: str | None = None
    ocr_mean_conf: float | None = None
    warnings: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n".join("   ".join(c.text for c in row) for row in self.rows)

    def stats(self) -> dict:
        return {
            "kind": self.kind, "pages": self.pages, "cells": len(self.cells), "rows": len(self.rows),
            "chars": sum(len(c.text) for c in self.cells), "ocr_used": self.ocr_used, "ocr_engine": self.ocr_engine,
            "ocr_mean_conf": round(self.ocr_mean_conf, 3) if self.ocr_mean_conf is not None else None,
            "warnings": self.warnings,
        }


# ----------------------------------------------------------------------------
# Geometry helpers
# ----------------------------------------------------------------------------
def group_rows(cells: list[Cell]) -> list[list[Cell]]:
    """Cluster cells into visual rows by vertical-centre proximity, page by page."""
    rows: list[list[Cell]] = []
    for page in sorted({c.page for c in cells}):
        pcells = sorted((c for c in cells if c.page == page), key=lambda c: (c.yc, c.x0))
        current: list[Cell] = []
        for c in pcells:
            if current:
                ref = sum(x.yc for x in current) / len(current)
                tol = max(2.5, 0.5 * min(c.h, min(x.h for x in current)))
                if abs(c.yc - ref) <= tol:
                    current.append(c)
                    continue
                rows.append(sorted(current, key=lambda x: x.x0))
            current = [c]
        if current:
            rows.append(sorted(current, key=lambda x: x.x0))
    return rows


def merge_words(words: list[Cell], gap_factor: float = 0.6, min_gap: float = 4.0) -> list[Cell]:
    """Merge horizontally adjacent words of the same row into cells (column-aware)."""
    cells: list[Cell] = []
    for row in group_rows(words):
        cur: Cell | None = None
        for w in row:
            if cur and w.x0 - cur.x1 <= max(min_gap, gap_factor * min(w.h, cur.h)):
                cur = Cell(cur.text + " " + w.text, cur.x0, min(cur.y0, w.y0), w.x1, max(cur.y1, w.y1),
                           cur.page, min(cur.conf, w.conf))
            else:
                if cur:
                    cells.append(cur)
                cur = Cell(w.text, w.x0, w.y0, w.x1, w.y1, w.page, w.conf)
        if cur:
            cells.append(cur)
    return cells


# ----------------------------------------------------------------------------
# OCR providers
# ----------------------------------------------------------------------------
_PROVIDER_ERRORS: list[str] = []


def _fix_ocr_text(t: str) -> str:
    t = t.replace("—", "-").replace("–", "-")
    # Common confusions inside numbers: O->0, l/I->1 when surrounded by digits.
    t = re.sub(r"(?<=\d)[Oo](?=[\d,.])|(?<=[\d,.])[Oo](?=\d)", "0", t)
    t = re.sub(r"(?<=\d)[lI](?=\d)", "1", t)
    t = re.sub(r"(?<=\d)\s*,\s*(?=\d{2,3}\b)", ",", t)  # "1,05 , 610.00" -> "1,05,610.00"
    return t.strip()


def estimate_skew(img) -> float:
    """Projection-profile deskew: the rotation that makes text rows sharpest (max row-to-row ink change).
    Coarse-to-fine search keeps it fast (~30 small rotations)."""
    import numpy as np
    from PIL import Image

    small = img.convert("L").resize((max(1, img.width // 6), max(1, img.height // 6)))

    def score(a: float) -> float:
        rot = small.rotate(a, resample=Image.BILINEAR, fillcolor=255)
        ink = (np.asarray(rot) < 140).sum(axis=1).astype(np.float64)
        return float(np.sum(np.diff(ink) ** 2))

    coarse = max(np.arange(-4.0, 4.01, 0.5), key=lambda a: score(float(a)))
    fine = max(np.arange(coarse - 0.5, coarse + 0.51, 0.1), key=lambda a: score(float(a)))
    return round(float(fine), 2)


def _prep(img):
    """Scan clean-up: grayscale, deskew, auto-contrast, mild unsharp mask."""
    from PIL import Image, ImageFilter, ImageOps
    g = img.convert("L")
    angle = estimate_skew(g)
    if abs(angle) >= 0.15:
        g = g.rotate(angle, resample=Image.BICUBIC, fillcolor=255)
    g = ImageOps.autocontrast(g, cutoff=1)
    _prep.last_angle = angle
    return g.filter(ImageFilter.UnsharpMask(2, 120, 3))


def _rapidocr(img) -> list[Cell]:
    import numpy as np
    from rapidocr_onnxruntime import RapidOCR  # type: ignore
    global _RAPID
    try:
        _RAPID
    except NameError:
        _RAPID = RapidOCR()
    res, _ = _RAPID(np.array(img.convert("RGB")))
    cells = []
    for box, text, score in res or []:
        xs, ys = [p[0] for p in box], [p[1] for p in box]
        cells.append(Cell(_fix_ocr_text(text), min(xs), min(ys), max(xs), max(ys), 0, float(score)))
    return cells


def _winrt(img) -> list[Cell]:
    import asyncio

    import winrt.windows.graphics.imaging as imaging  # type: ignore
    import winrt.windows.media.ocr as wocr  # type: ignore
    import winrt.windows.storage.streams as streams  # type: ignore

    rgba = img.convert("RGBA")
    w, h = rgba.size

    async def go():
        dw = streams.DataWriter()
        dw.write_bytes(rgba.tobytes())
        bmp = imaging.SoftwareBitmap.create_copy_from_buffer(dw.detach_buffer(), imaging.BitmapPixelFormat.RGBA8, w, h)
        engine = wocr.OcrEngine.try_create_from_user_profile_languages()
        if engine is None:
            raise RuntimeError("no Windows OCR language installed")
        return await engine.recognize_async(bmp)

    result = asyncio.run(go())
    cells = []
    for line in result.lines:
        # WinRT lines are good cells, but split them where a wide gap reveals a column break
        cur = None
        for word in line.words:
            r = word.bounding_rect
            wc = Cell(word.text, r.x, r.y, r.x + r.width, r.y + r.height, 0, 0.9)
            if cur and wc.x0 - cur.x1 > 2.2 * max(cur.h, wc.h):
                cells.append(cur)
                cur = None
            if cur is None:
                cur = wc
            else:
                cur = Cell(cur.text + " " + wc.text, cur.x0, min(cur.y0, wc.y0), wc.x1, max(cur.y1, wc.y1), 0, 0.9)
        if cur:
            cur.text = _fix_ocr_text(cur.text)
            cells.append(cur)
    return cells


def _tesseract(img) -> list[Cell]:
    exe = shutil.which("tesseract")
    if not exe:
        raise RuntimeError("tesseract not on PATH")
    with tempfile.TemporaryDirectory() as td:
        p = f"{td}/page.png"
        img.save(p)
        out = subprocess.run([exe, p, "stdout", "--psm", "4", "tsv"], capture_output=True, text=True, timeout=120).stdout
    words = []
    for line in out.splitlines()[1:]:
        parts = line.split("\t")
        if len(parts) == 12 and parts[11].strip() and float(parts[10]) >= 0:
            x, y, w, h = map(float, parts[6:10])
            words.append(Cell(parts[11], x, y, x + w, y + h, 0, float(parts[10]) / 100))
    return [Cell(_fix_ocr_text(c.text), c.x0, c.y0, c.x1, c.y1, 0, c.conf) for c in merge_words(words)]


_PROVIDERS: list | None = None


def _providers() -> list[tuple[str, object]]:
    """All OCR providers usable on this host, best first."""
    global _PROVIDERS
    if _PROVIDERS is not None:
        return _PROVIDERS
    _PROVIDERS = []
    for name, fn, probe in (
        ("RapidOCR", _rapidocr, "rapidocr_onnxruntime"),
        ("Windows OCR", _winrt, "winrt.windows.media.ocr"),
        ("Tesseract", _tesseract, None),
    ):
        try:
            if probe:
                __import__(probe)
                if name == "RapidOCR":
                    import onnxruntime  # noqa: F401  (fails on hosts that block its DLL)
            elif not shutil.which("tesseract"):
                raise RuntimeError("not on PATH")
            _PROVIDERS.append((name, fn))
        except Exception as e:
            _PROVIDER_ERRORS.append(f"{name}: {type(e).__name__}")
    return _PROVIDERS


def ocr_status() -> str:
    ps = _providers()
    return " → ".join(n for n, _ in ps) if ps else "unavailable (" + "; ".join(_PROVIDER_ERRORS) + ")"


def _ocr_page(img, page_no: int, scale: float) -> tuple[list[Cell], str]:
    """Run the best available OCR provider; if it fails or reads nothing, fall through to the next."""
    prepped = None
    name, cells = "none", []
    for name, fn in _providers():
        try:
            if prepped is None:
                prepped = _prep(img)
            cells = fn(prepped)
            if cells:
                break
            log.warning("OCR provider %s returned no text; trying next", name)
        except Exception:
            log.exception("OCR provider %s failed; trying next", name)
            cells = []
    if not cells:
        return [], "none"
    for c in cells:
        c.x0, c.x1, c.y0, c.y1, c.page = c.x0 * scale, c.x1 * scale, c.y0 * scale, c.y1 * scale, page_no
    angle = getattr(_prep, "last_angle", 0.0)
    return [c for c in cells if c.text], (f"{name}, deskewed {angle:+.1f}°" if abs(angle) >= 0.15 else name)


# ----------------------------------------------------------------------------
# Public entry point
# ----------------------------------------------------------------------------
def read_document(data: bytes, filename: str) -> Document:
    name = filename.lower()
    if name.endswith(IMAGE_EXT):
        from PIL import Image
        img = Image.open(io.BytesIO(data))
        scale = 595.0 / img.width  # normalise to A4 point space so geometry thresholds behave
        cells, engine = _ocr_page(img, 0, scale)
        doc = Document("image", 1, cells, page_width=595.0, page_height=img.height * scale,
                       ocr_used=True, ocr_engine=engine)
    else:
        import pdfplumber
        import pypdfium2 as pdfium

        cells: list[Cell] = []
        ocr_pages, engine = 0, None
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            n_pages = len(pdf.pages)
            pw, ph = (pdf.pages[0].width, pdf.pages[0].height) if n_pages else (595.0, 842.0)
            scanned_pages = []
            for i, page in enumerate(pdf.pages):
                words = page.extract_words(x_tolerance=1.5, y_tolerance=2.5, keep_blank_chars=False)
                if sum(len(w["text"]) for w in words) >= 25:
                    cells.extend(merge_words([Cell(w["text"], w["x0"], w["top"], w["x1"], w["bottom"], i, 1.0)
                                              for w in words]))
                else:
                    scanned_pages.append(i)
        if scanned_pages:
            pdf2 = pdfium.PdfDocument(data)
            for i in scanned_pages:
                dpi = 220
                img = pdf2[i].render(scale=dpi / 72).to_pil()
                page_cells, engine = _ocr_page(img, i, 72.0 / dpi)
                cells.extend(page_cells)
                ocr_pages += 1
            pdf2.close()
        kind = "scanned-pdf" if ocr_pages and ocr_pages == n_pages else "text-pdf"
        doc = Document(kind, n_pages, cells, ocr_used=ocr_pages > 0, ocr_engine=engine, page_width=pw, page_height=ph)
    if doc.ocr_used and doc.ocr_engine == "none":
        doc.warnings.append("Scanned content found but no local OCR engine is available on this host")
    doc.cells = [c for c in doc.cells if c.text]
    doc.rows = group_rows(doc.cells)
    if doc.ocr_used and doc.cells:
        doc.ocr_mean_conf = sum(c.conf for c in doc.cells) / len(doc.cells)
    return doc

"""Pages to pictures, pictures to pages, and finding text on a page."""
from __future__ import annotations

import io
import threading
import zipfile
from contextlib import contextmanager

import pypdfium2 as pdfium
from PIL import Image, ImageOps
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from app.core.exceptions import ValidationError
from app.services.pdf_metadata import finalise
from app.services.pdf_tools import (
    MAX_IMAGE_PIXELS,
    ZIP_TYPE,
    Source,
    ToolResult,
    _save,
    _shown_size,
    _to_page,
    _to_shown,
    parse_pages,
    safe_name,
)

MAX_PICTURES = 500
# PDFium is not thread-safe, and requests run in a thread pool.
_pdfium = threading.Lock()


@contextmanager
def opened(data: bytes):
    """A PDFium document, with exclusive use of the library while it is open."""
    with _pdfium:
        document = pdfium.PdfDocument(data)
        try:
            # Without this, the answers in form fields are not drawn.
            document.init_forms()
            yield document
        finally:
            document.close()


def render(document, index: int, dpi: int) -> Image.Image:
    page = document[index]
    scale = dpi / 72
    width, height = page.get_size()
    if width * height * scale * scale > MAX_IMAGE_PIXELS:
        # A huge drawing at full detail would exhaust memory; draw it smaller.
        scale = (MAX_IMAGE_PIXELS / (width * height)) ** 0.5
    try:
        return page.render(scale=scale).to_pil()
    finally:
        page.close()


def page_text(document, index: int) -> str:
    page = document[index]
    text = page.get_textpage()
    try:
        return text.get_text_bounded()
    finally:
        text.close()
        page.close()


def text_under(document, index: int, page, areas) -> list[str]:
    """The text inside each displayed area (left, top, right, bottom)."""
    _, height = _shown_size(page)
    a, b, c, d, e, f = _to_page(page)
    handle = document[index]
    text = handle.get_textpage()
    try:
        found = []
        for x0, y0, x1, y1 in areas:
            points = [(a * x + c * y + e, b * x + d * y + f) for x, y in ((x0, height - y0), (x1, height - y1))]
            xs, ys = sorted(p[0] for p in points), sorted(p[1] for p in points)
            found.append(text.get_text_bounded(left=xs[0], bottom=ys[0], right=xs[1], top=ys[1]))
        return found
    finally:
        text.close()
        handle.close()


def find_text(source: Source, wanted: str, *, match_case: bool = False) -> list[dict]:
    """Every place the text appears, as displayed boxes ready to redact."""
    wanted = wanted.strip()
    if not wanted:
        raise ValidationError("Enter the text to look for")
    matches: list[dict] = []
    with opened(source.data) as document:
        for index in range(source.page_count):
            page = source.reader.pages[index]
            _, height = _shown_size(page)
            handle = document[index]
            text = handle.get_textpage()
            try:
                search = text.search(wanted, match_case=match_case)
                while (hit := search.get_next()) is not None:
                    for number in range(text.count_rects(*hit)):
                        left, bottom, right, top = text.get_rect(number)
                        (x0, y0), (x1, y1) = _to_shown(page, left, bottom), _to_shown(page, right, top)
                        # A little room, so no edge of a letter shows.
                        matches.append(
                            {
                                "page": index + 1,
                                "x": min(x0, x1) - 1.5,
                                "y": height - max(y0, y1) - 1.5,
                                "w": abs(x1 - x0) + 3,
                                "h": abs(y1 - y0) + 3,
                            }
                        )
                    if len(matches) > 2000:
                        raise ValidationError("That text appears too many times. Search for something longer.")
                search.close()
            finally:
                text.close()
                handle.close()
    return matches


def to_images(source: Source, *, format: str = "jpg", dpi: int = 150, pages: str = "", mode: str = "pages") -> ToolResult:
    indexes = parse_pages(pages, source.page_count)
    if mode == "embedded":
        return _embedded(source, indexes)
    if len(indexes) > MAX_PICTURES:
        raise ValidationError(f"Choose at most {MAX_PICTURES} pages at a time")
    kind, media = ("PNG", "image/png") if format == "png" else ("JPEG", "image/jpeg")

    def encode(document, index: int) -> bytes:
        buffer = io.BytesIO()
        picture = render(document, index, dpi).convert("RGB")
        picture.save(buffer, kind, **({"quality": 90} if kind == "JPEG" else {}), dpi=(dpi, dpi))
        return buffer.getvalue()

    with opened(source.data) as document:
        if len(indexes) == 1:
            return ToolResult(encode(document, indexes[0]), f"-page-{indexes[0] + 1}", media, page_count=1)
        buffer = io.BytesIO()
        width = len(str(source.page_count))
        with zipfile.ZipFile(buffer, "w") as archive:
            for index in indexes:
                archive.writestr(f"page-{index + 1:0{width}d}.{format}", encode(document, index))
    return ToolResult(buffer.getvalue(), "-images", ZIP_TYPE, page_count=len(indexes))


def _embedded(source: Source, indexes: list[int]) -> ToolResult:
    """The pictures placed in the document, at their own size."""
    buffer = io.BytesIO()
    seen: set[bytes] = set()
    count = skipped = 0
    with zipfile.ZipFile(buffer, "w") as archive:
        for index in indexes:
            images = source.reader.pages[index].images
            for name in images.keys():
                try:
                    image = images[name]
                    if image.data in seen:
                        continue
                    seen.add(image.data)
                    count += 1
                    extension = image.name.rsplit(".", 1)[-1]
                    archive.writestr(f"page-{index + 1}-picture-{count}.{safe_name(extension)}", image.data)
                except Exception:  # noqa: BLE001 -- unusual encodings: skip one, keep the rest
                    skipped += 1
    if not count:
        raise ValidationError("This document has no pictures to take out")
    notice = f"{skipped} picture(s) use a format that could not be read." if skipped else None
    return ToolResult(buffer.getvalue(), "-pictures", ZIP_TYPE, page_count=count, notice=notice)


SHEETS = {"letter": (612.0, 792.0), "a4": (595.28, 841.89)}


def from_images(images: list[tuple[str, bytes]], *, size: str = "letter", margin: float = 0, title: str = "") -> ToolResult:
    """One page per picture. `size` "fit" makes each page match its picture."""
    from pypdf import PdfWriter

    packet = io.BytesIO()
    pdf = canvas.Canvas(packet, pageCompression=1)
    for name, data in images:
        try:
            opened_image = Image.open(io.BytesIO(data))
            if opened_image.width * opened_image.height > MAX_IMAGE_PIXELS:
                raise ValidationError(f"{name} is too large")
            is_photo = opened_image.format == "JPEG"
            # Phones store photos sideways with a note to turn them.
            picture = ImageOps.exif_transpose(opened_image)
            if picture.mode in ("RGBA", "LA", "P"):
                picture = picture.convert("RGBA")
                sheet = Image.new("RGBA", picture.size, "white")
                picture = Image.alpha_composite(sheet, picture)
            picture = picture.convert("RGB")
        except ValidationError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ValidationError(f"{name} could not be read. Use JPG or PNG pictures.") from exc
        if is_photo:
            # Saved again rather than embedded as is: a photo's hidden data can
            # include where it was taken.
            encoded = io.BytesIO()
            picture.save(encoded, "JPEG", quality=92)
            encoded.seek(0)
            drawn = ImageReader(encoded)
        else:
            drawn = ImageReader(picture)
        if size == "fit":
            # 96 pixels to the inch, held to a sheet size readers accept.
            scale = min(0.75, 14000 / max(picture.size))
            page_w, page_h = (max(side * scale, 3) + 2 * margin for side in picture.size)
        else:
            page_w, page_h = SHEETS[size]
            if picture.width > picture.height:
                page_w, page_h = page_h, page_w
        pdf.setPageSize((page_w, page_h))
        pdf.drawImage(drawn, margin, margin, page_w - 2 * margin, page_h - 2 * margin, preserveAspectRatio=True, anchor="c")
        pdf.showPage()
    pdf.save()
    writer = PdfWriter(clone_from=packet)
    finalise(writer, info={}, changes={"title": title})
    return ToolResult(_save(writer), "", page_count=len(images))

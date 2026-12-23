"""The PDF toolbox: one function per tool, bytes in and bytes out.

Nothing here touches storage or the database. Page numbers are 1-indexed at
this boundary, as people count them.
"""
from __future__ import annotations

import io
import logging
import math
import re
import zipfile
from dataclasses import dataclass, field
from datetime import datetime

from PIL import Image
from pypdf import PasswordType, PdfReader, PdfWriter, Transformation
from pypdf.constants import UserAccessPermissions
from pypdf.generic import (
    ArrayObject,
    DecodedStreamObject,
    DictionaryObject,
    NameObject,
    NumberObject,
    RectangleObject,
    StreamObject,
)
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas

from app.core.exceptions import ValidationError
from app.services.pdf_metadata import ensure_info, finalise, pdf_date_to_iso, read_info, read_xmp

logger = logging.getLogger(__name__)

MAX_PAGES = 3000
MAX_IMAGE_PIXELS = 60_000_000
FONT = "Helvetica"
PDF_TYPE = "application/pdf"
ZIP_TYPE = "application/zip"
POSITIONS = {
    f"{edge}-{side}": (edge, side) for edge in ("top", "bottom") for side in ("left", "center", "right")
}


@dataclass
class ToolResult:
    data: bytes
    suffix: str  # appended to the source file name, e.g. "-rotated"
    media_type: str = PDF_TYPE
    page_count: int = 0
    notice: str | None = None


@dataclass
class Source:
    """An opened upload, with the metadata its output should carry on."""

    reader: PdfReader
    data: bytes
    name: str = "document"
    info: dict[str, str] = field(default_factory=dict)
    xmp: bytes | None = None

    @property
    def page_count(self) -> int:
        return len(self.reader.pages)


# -- opening and saving ------------------------------------------------------


def _repair(data: bytes) -> bytes | None:
    """The document rewritten by PDFium, which copes with more damage."""
    from app.services import pdf_images  # it builds on this module

    try:
        with pdf_images.opened(data) as document:
            buffer = io.BytesIO()
            document.save(buffer)
            return buffer.getvalue()
    except Exception:  # noqa: BLE001 -- past repair, or it needs a password
        return None


def open_pdf(data: bytes, name: str = "document", *, repair: bool = True) -> Source:
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise ValidationError(f"{name} is password protected. Use Unlock on it first.")
        count = len(reader.pages)
    except ValidationError:
        raise
    except Exception as exc:  # noqa: BLE001 -- pypdf raises many types on bad input
        repaired = _repair(data) if repair else None
        if repaired is None:
            raise ValidationError(f"{name} could not be read. The file may be damaged.") from exc
        return open_pdf(repaired, name, repair=False)
    if count == 0:
        raise ValidationError(f"{name} has no pages")
    if count > MAX_PAGES:
        raise ValidationError(f"{name} has {count} pages; the limit is {MAX_PAGES}")
    return Source(reader=reader, data=data, name=name, info=read_info(reader), xmp=read_xmp(reader))


def _clone(source: Source) -> PdfWriter:
    return PdfWriter(clone_from=io.BytesIO(source.data))


def _save(writer: PdfWriter) -> bytes:
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def _finish(writer: PdfWriter, suffix: str, notice: str | None = None) -> ToolResult:
    """Save a cloned document, whose own metadata is still on it."""
    finalise(writer)
    return ToolResult(_save(writer), suffix, page_count=len(writer.pages), notice=notice)


def _subset(source: Source, indexes: list[int], replace: dict | None = None, hide=lambda text: False) -> PdfWriter:
    """A new document holding only these pages, in this order.

    `replace` swaps a page for another one; `hide` says which bookmark titles
    and metadata values must not be carried over. Redaction uses both.

    Built by copying pages in, never by removing them from a clone: a page that
    was taken out must not still be sitting, recoverable, inside the file.
    """
    writer = PdfWriter()
    for index in indexes:
        writer.add_page((replace or {}).get(index) or source.reader.pages[index])
    _drop_outside_references(writer)
    _carry_bookmarks(source, writer, indexes, hide)
    _carry_form(source, writer)
    info = {key: value for key, value in source.info.items() if not hide(value)}
    # A redacted file gets no XMP: it can hold anything, in any structure.
    finalise(writer, info=info, xmp=None if replace else source.xmp)
    return writer


def _drop_outside_references(writer: PdfWriter) -> None:
    """Cut every reference that leads from a kept page to one left behind."""
    kept = {page.indirect_reference.idnum for page in writer.pages}
    for page in writer.pages:
        for key in ("/B", "/StructParents", "/AA"):
            if key in page:
                del page[key]
        annotations = page.get("/Annots")
        if annotations is None:
            continue
        survivors = ArrayObject()
        for reference in annotations.get_object():
            annotation = reference.get_object()
            if not isinstance(annotation, DictionaryObject):
                continue
            if "/P" in annotation:
                annotation[NameObject("/P")] = page.indirect_reference
            action = annotation.get("/A")
            action = action.get_object() if action is not None else None
            target = annotation.get("/Dest")
            if target is None and isinstance(action, DictionaryObject):
                target = action.get("/D")
            target = target.get_object() if target is not None else None
            if annotation.get("/Subtype") == "/Link" and target is not None:
                head = target[0] if isinstance(target, ArrayObject) and target else None
                if getattr(head, "idnum", None) not in kept:
                    continue
            survivors.append(reference)
        page[NameObject("/Annots")] = survivors


def _outline(source: Source) -> list[dict]:
    """Every bookmark with its nesting level, for the bookmark editor."""
    found: list[dict] = []

    def walk(items, level: int) -> None:
        for item in items:
            if isinstance(item, list):
                walk(item, level + 1)
                continue
            index = source.reader.get_destination_page_number(item)
            if index is not None and index >= 0:
                found.append({"title": str(item.title or ""), "page": index + 1, "level": min(level, 5)})

    try:
        walk(source.reader.outline, 0)
    except Exception:  # noqa: BLE001 -- broken outlines are common and not fatal
        logger.warning("Unreadable bookmarks ignored")
    return found


def _bookmark_pages(source: Source) -> list[tuple[str, int]]:
    """Top-level bookmarks as (title, page index), in page order."""
    found: list[tuple[str, int]] = []
    try:
        for item in source.reader.outline:
            if isinstance(item, list):
                continue
            index = source.reader.get_destination_page_number(item)
            if index is not None and index >= 0:
                found.append((str(item.title or "Section"), index))
    except Exception:  # noqa: BLE001 -- broken outlines are common and not fatal
        logger.warning("Unreadable bookmarks ignored")
    return sorted(found, key=lambda entry: entry[1])


def _carry_bookmarks(source: Source, writer: PdfWriter, indexes: list[int], hide) -> None:
    where: dict[int, int] = {}
    for position, index in enumerate(indexes):
        where.setdefault(index, position)
    for title, index in _bookmark_pages(source):
        if index in where and not hide(title):
            writer.add_outline_item(title, where[index])


def _carry_form(source: Source, writer: PdfWriter) -> None:
    """Register the copied form widgets, or the output's fields go dead."""
    original = source.reader.trailer["/Root"].get("/AcroForm")
    if original is None:
        return
    original = original.get_object()
    seen: set[int] = set()
    kept_widgets = set()
    fields = ArrayObject()
    tops = []
    for page in writer.pages:
        for reference in page.get("/Annots", ArrayObject()).get_object():
            widget = reference.get_object()
            if widget.get("/Subtype") != "/Widget":
                continue
            kept_widgets.add(reference.idnum)
            top = reference
            while "/Parent" in top.get_object():
                top = top.get_object().raw_get("/Parent")
            if top.idnum not in seen:
                seen.add(top.idnum)
                tops.append(top)
                fields.append(top)
    if not fields:
        return

    def prune(node: DictionaryObject) -> None:
        # A field may have widgets on pages that were not copied.
        if "/Kids" not in node:
            return
        kids = ArrayObject()
        for kid in node["/Kids"].get_object():
            child = kid.get_object()
            if child.get("/Subtype") == "/Widget" and "/Kids" not in child:
                if kid.idnum in kept_widgets:
                    kids.append(kid)
                continue
            prune(child)
            if len(child.get("/Kids", [])):
                kids.append(kid)
        node[NameObject("/Kids")] = kids

    for top in tops:
        prune(top.get_object())
    form = DictionaryObject({NameObject("/Fields"): fields})
    for key in ("/DR", "/DA", "/NeedAppearances", "/Q"):
        if key in original:
            form[NameObject(key)] = original[key].clone(writer)
    writer._root_object[NameObject("/AcroForm")] = writer._add_object(form)


# -- page selection ----------------------------------------------------------

_RANGE = re.compile(r"^(\d+)?\s*(-)?\s*(\d+)?$")


def parse_groups(text: str, total: int) -> list[list[int]]:
    """"1-3, 5, 8-" -> [[0, 1, 2], [4], [7 .. last]]. Order is kept."""
    groups: list[list[int]] = []
    for part in re.split(r"[,;]", text.replace("–", "-")):
        part = part.strip()
        if not part:
            continue
        match = _RANGE.match(part)
        if not match or not (match.group(1) or match.group(3)):
            raise ValidationError(f'"{part}" is not a page or a range. Try 1-3, 5, 8-10')
        start = int(match.group(1) or 1)
        end = int(match.group(3) or total) if match.group(2) else start
        if start < 1 or end < 1 or start > total or end > total:
            raise ValidationError(f'"{part}" is outside this document, which has {total} pages')
        step = 1 if end >= start else -1
        groups.append([number - 1 for number in range(start, end + step, step)])
    if not groups:
        raise ValidationError("Choose at least one page")
    if sum(map(len, groups)) > MAX_PAGES:
        raise ValidationError(f"That selects more than {MAX_PAGES} pages")
    return groups


def parse_pages(text: str | None, total: int) -> list[int]:
    """Unique page indexes in document order. Blank means every page."""
    if not (text or "").strip():
        return list(range(total))
    return sorted({index for group in parse_groups(text or "", total) for index in group})


# -- page tools --------------------------------------------------------------


def inspect(data: bytes, name: str) -> dict:
    """What the UI needs to know before a tool runs."""
    try:
        encrypted = PdfReader(io.BytesIO(data)).is_encrypted
    except Exception as exc:  # noqa: BLE001
        raise ValidationError(f"{name} could not be read. The file may be damaged.") from exc
    if encrypted:
        return {"encrypted": True, "page_count": None, "size": len(data)}
    source = open_pdf(data, name)
    form = source.reader.trailer["/Root"].get("/AcroForm")
    form = form.get_object() if form is not None else {}
    return {
        "encrypted": False,
        "page_count": source.page_count,
        "size": len(data),
        "has_form": bool(form.get("/Fields")),
        # Bit 1 of SigFlags: the document contains a certificate signature,
        # which any rewrite invalidates.
        "digitally_signed": bool(int(form.get("/SigFlags", 0)) & 1),
        "bookmarks": len(_bookmark_pages(source)),
        "outline": _outline(source),
        "fields": form_fields(source),
        "metadata": {
            "title": source.info.get("/Title", ""),
            "author": source.info.get("/Author", ""),
            "subject": source.info.get("/Subject", ""),
            "keywords": source.info.get("/Keywords", ""),
            "creator": source.info.get("/Creator", ""),
            "producer": source.info.get("/Producer", ""),
            "created": pdf_date_to_iso(source.info.get("/CreationDate")),
            "modified": pdf_date_to_iso(source.info.get("/ModDate")),
        },
    }


def _field_name(widget) -> str:
    names: list[str] = []
    node = widget
    while node is not None:
        if "/T" in node:
            names.insert(0, str(node["/T"]))
        parent = node.get("/Parent")
        node = parent.get_object() if parent is not None else None
    return ".".join(names)


def _on_state(widget) -> str | None:
    """The name a checkbox or radio button takes when it is ticked."""
    appearances = widget.get("/AP")
    normal = appearances.get_object().get("/N") if appearances is not None else None
    normal = normal.get_object() if normal is not None else None
    if isinstance(normal, DictionaryObject) and not isinstance(normal, StreamObject):
        return next((str(key) for key in normal if key != "/Off"), None)
    return None


def _widget_kind(widget) -> str | None:
    kind, flags = _inherited(widget, "/FT"), int(_inherited(widget, "/Ff") or 0)
    if kind == "/Tx":
        return "text"
    if kind == "/Ch":
        return "choice"
    if kind == "/Btn" and not flags & (1 << 16):
        return "radio" if flags & (1 << 15) else "checkbox"
    return None


def _choices(widget) -> list[tuple[str, str]]:
    """(stored value, shown text) for a list field."""
    result = []
    for option in _inherited(widget, "/Opt") or []:
        option = option.get_object()
        pair = (option[0], option[1]) if isinstance(option, ArrayObject) and len(option) > 1 else (option, option)
        result.append((str(pair[0]), str(pair[1])))
    return result


def form_fields(source: Source) -> list[dict]:
    """The fillable fields, placed in points from the top left as displayed."""
    if source.reader.trailer["/Root"].get("/AcroForm") is None:
        return []
    found: list[dict] = []
    for number, page in enumerate(source.reader.pages, start=1):
        _, height = _shown_size(page)
        for reference in page.get("/Annots", ArrayObject()).get_object():
            widget = reference.get_object()
            if not isinstance(widget, DictionaryObject) or widget.get("/Subtype") != "/Widget":
                continue
            kind, name = _widget_kind(widget), _field_name(widget)
            flags = int(_inherited(widget, "/Ff") or 0)
            if not kind or not name or flags & 1 or int(widget.get("/F", 0)) & (2 | 32):
                continue
            rect = [float(v) for v in widget["/Rect"]]
            (x0, y0), (x1, y1) = (_to_shown(page, *point) for point in (rect[:2], rect[2:]))
            value = _inherited(widget, "/V")
            found.append(
                {
                    "name": name,
                    "type": kind,
                    "page": number,
                    "x": min(x0, x1),
                    "y": height - max(y0, y1),
                    "w": abs(x1 - x0),
                    "h": abs(y1 - y0),
                    "value": "" if value is None or value == "/Off" else str(value),
                    "on": (_on_state(widget) or "/Yes") if kind in ("checkbox", "radio") else None,
                    "options": [{"value": v, "label": t} for v, t in _choices(widget)] if kind == "choice" else [],
                    "multiline": kind == "text" and bool(flags & (1 << 12)),
                    "max_length": int(_inherited(widget, "/MaxLen") or 0) or None,
                }
            )
    return found


def merge(sources: list[Source], *, title: str = "", bookmarks: bool = True) -> ToolResult:
    if len(sources) < 2:
        raise ValidationError("Add at least two PDFs to merge")
    if sum(source.page_count for source in sources) > MAX_PAGES:
        raise ValidationError(f"The merged document would exceed {MAX_PAGES} pages")
    writer = PdfWriter()
    for source in sources:
        writer.append(source.reader, outline_item=source.name if bookmarks else None, import_outline=bookmarks)
    # A merge is a new document, not a new version of its first part.
    finalise(writer, info={}, changes={"title": title})
    return ToolResult(_save(writer), "-merged", page_count=len(writer.pages))


def organize(source: Source, pages: list[tuple[int, int]]) -> ToolResult:
    """Rebuild the document from (page number, extra clockwise rotation)."""
    if not pages:
        raise ValidationError("Keep at least one page")
    if len(pages) > MAX_PAGES:
        raise ValidationError(f"The limit is {MAX_PAGES} pages")
    for number, angle in pages:
        if not 1 <= number <= source.page_count:
            raise ValidationError(f"Page {number} does not exist")
        _check_angle(angle)
    writer = _subset(source, [number - 1 for number, _ in pages])
    for page, (_, angle) in zip(writer.pages, pages, strict=True):
        if angle % 360:
            page.rotate(angle)
    return ToolResult(_save(writer), "-organized", page_count=len(writer.pages))


def extract(source: Source, pages: str) -> ToolResult:
    indexes = [index for group in parse_groups(pages, source.page_count) for index in group]
    writer = _subset(source, indexes)
    return ToolResult(_save(writer), "-extracted", page_count=len(indexes))


def delete(source: Source, pages: str) -> ToolResult:
    gone = {index for group in parse_groups(pages, source.page_count) for index in group}
    keep = [index for index in range(source.page_count) if index not in gone]
    if not keep:
        raise ValidationError("That would delete every page. Keep at least one.")
    return ToolResult(_save(_subset(source, keep)), "-edited", page_count=len(keep))


def rotate(source: Source, angle: int, pages: str = "") -> ToolResult:
    _check_angle(angle)
    if angle % 360 == 0:
        raise ValidationError("Choose a rotation")
    writer = _clone(source)
    for index in parse_pages(pages, source.page_count):
        writer.pages[index].rotate(angle)
    return _finish(writer, "-rotated")


def _check_angle(angle: int) -> None:
    if angle % 90:
        raise ValidationError("Pages rotate in steps of 90 degrees")


def split(
    source: Source,
    mode: str,
    *,
    ranges: str = "",
    every: int = 1,
    max_mb: float = 5.0,
    direction: str = "vertical",
) -> ToolResult:
    total = source.page_count
    notice = None
    labels: list[str] = []
    if mode == "half":
        return _split_in_half(source, direction)
    if mode == "ranges":
        groups = parse_groups(ranges, total)
    elif mode == "every":
        if every < 1:
            raise ValidationError("Pages per file must be at least 1")
        groups = [list(range(start, min(start + every, total))) for start in range(0, total, every)]
    elif mode == "bookmarks":
        marks = _bookmark_pages(source)
        if not marks:
            raise ValidationError("This document has no bookmarks to split by")
        starts: dict[int, str] = {}
        for title, index in marks:
            starts.setdefault(index, title)
        if 0 not in starts:
            starts[0] = "Start"
        order = sorted(starts)
        groups = [list(range(a, b)) for a, b in zip(order, [*order[1:], total], strict=True)]
        labels = [starts[index] for index in order]
    elif mode == "size":
        groups, notice = _groups_by_size(source, max_mb)
    else:
        raise ValidationError("Unknown way to split")

    buffer = io.BytesIO()
    width = len(str(len(groups)))
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for number, group in enumerate(groups, start=1):
            if labels:
                label = safe_name(labels[number - 1])
            elif len(group) == 1:
                label = f"page-{group[0] + 1}"
            else:
                label = f"pages-{group[0] + 1}-{group[-1] + 1}"
            archive.writestr(f"{number:0{width}d}-{label}.pdf", _save(_subset(source, group)))
    return ToolResult(buffer.getvalue(), "-split", ZIP_TYPE, page_count=len(groups), notice=notice)


def _groups_by_size(source: Source, max_mb: float) -> tuple[list[list[int]], str | None]:
    if max_mb <= 0:
        raise ValidationError("The size limit must be more than zero")
    limit = int(max_mb * 1024 * 1024)
    # Each page is weighed alone. Pages share fonts and images, so a real file
    # comes out at or under the sum and the limit holds.
    weights = [len(_save(_subset(source, [index]))) for index in range(source.page_count)]
    groups: list[list[int]] = [[]]
    used = 0
    for index, weight in enumerate(weights):
        if groups[-1] and used + weight > limit:
            groups.append([])
            used = 0
        groups[-1].append(index)
        used += weight
    heavy = sum(weight > limit for weight in weights)
    notice = f"{heavy} page(s) are larger than the limit on their own, so those files exceed it." if heavy else None
    return groups, notice


def _split_in_half(source: Source, direction: str) -> ToolResult:
    if direction not in ("vertical", "horizontal"):
        raise ValidationError("Choose how to cut the pages")
    if source.page_count * 2 > MAX_PAGES:
        raise ValidationError(f"The result would exceed {MAX_PAGES} pages")
    writer = _subset(source, [index for index in range(source.page_count) for _ in range(2)])
    for position, page in enumerate(writer.pages):
        shown_w, shown_h = _shown_size(page)
        first = position % 2 == 0
        if direction == "vertical":
            box = (0, 0, shown_w / 2, shown_h) if first else (shown_w / 2, 0, shown_w, shown_h)
        else:
            box = (0, shown_h / 2, shown_w, shown_h) if first else (0, 0, shown_w, shown_h / 2)
        _set_visible(page, box, media=True)
    return ToolResult(_save(writer), "-halves", page_count=len(writer.pages))


# -- page geometry -----------------------------------------------------------


def _shown_size(page) -> tuple[float, float]:
    """Page size as a reader displays it: cropped, and turned by /Rotate."""
    box = page.cropbox
    width, height = float(box.width), float(box.height)
    return (height, width) if _rotation(page) in (90, 270) else (width, height)


def _rotation(page) -> int:
    return int(page.rotation or 0) % 360


def _to_page(page) -> tuple[float, float, float, float, float, float]:
    """Matrix from displayed coordinates (bottom-left origin) to page space."""
    box = page.cropbox
    left, bottom, right, top = (float(v) for v in (box.left, box.bottom, box.right, box.top))
    return {
        0: (1, 0, 0, 1, left, bottom),
        90: (0, 1, -1, 0, right, bottom),
        180: (-1, 0, 0, -1, right, top),
        270: (0, -1, 1, 0, left, top),
    }[_rotation(page)]


def _to_shown(page, x: float, y: float) -> tuple[float, float]:
    """The inverse of _to_page. The matrix is a pure rotation, so its inverse
    is its transpose."""
    a, b, c, d, e, f = _to_page(page)
    return a * (x - e) + b * (y - f), c * (x - e) + d * (y - f)


def _set_visible(page, shown: tuple[float, float, float, float], *, media: bool = False) -> None:
    a, b, c, d, e, f = _to_page(page)
    x0, y0, x1, y1 = shown
    points = [(a * x + c * y + e, b * x + d * y + f) for x, y in ((x0, y0), (x1, y1))]
    xs, ys = sorted(p[0] for p in points), sorted(p[1] for p in points)
    box = RectangleObject((xs[0], ys[0], xs[1], ys[1]))
    names = ["/CropBox", "/TrimBox", "/BleedBox", "/ArtBox"] + (["/MediaBox"] if media else [])
    for name in names:
        if name in ("/CropBox", "/MediaBox") or name in page:
            page[NameObject(name)] = RectangleObject(tuple(box))


def crop(source: Source, *, top: float, right: float, bottom: float, left: float, pages: str = "") -> ToolResult:
    """Trim margins, given in points as seen on screen."""
    if min(top, right, bottom, left) < 0:
        raise ValidationError("Margins cannot be negative")
    if not any((top, right, bottom, left)):
        raise ValidationError("Enter at least one margin to trim")
    writer = _clone(source)
    for index in parse_pages(pages, source.page_count):
        page = writer.pages[index]
        width, height = _shown_size(page)
        if width - left - right < 36 or height - top - bottom < 36:
            raise ValidationError(f"Those margins leave nothing of page {index + 1}")
        _set_visible(page, (left, bottom, width - right, height - top))
    return _finish(writer, "-cropped")


# -- drawing on pages --------------------------------------------------------


def _stamp(page, draw) -> None:
    """Draw on a page in displayed coordinates, whatever its crop or rotation."""
    width, height = _shown_size(page)
    packet = io.BytesIO()
    pdf = canvas.Canvas(packet, pagesize=(width, height))
    draw(pdf, width, height)
    pdf.save()
    packet.seek(0)
    page.merge_transformed_page(PdfReader(packet).pages[0], Transformation(_to_page(page)), expand=False)


def _check_text(text: str) -> None:
    try:
        text.encode("cp1252")
    except UnicodeEncodeError as exc:
        raise ValidationError(
            f'The character "{text[exc.start]}" cannot be printed. Use Latin letters, numbers and punctuation.'
        ) from exc


def add_text(
    source: Source,
    lines: dict[str, str],
    *,
    suffix: str,
    font_size: float = 10,
    margin: float = 28,
    pages: str = "",
    start: int = 1,
    labels: list[str] | None = None,
) -> ToolResult:
    """Page numbers, headers and footers. `labels` replaces the plain number
    with a given text for each page.

    `lines` maps a position to text, where {page}, {pages} and {date} are filled
    in. Numbering counts the chosen pages, so skipping a cover starts at 1 on
    the page after it.
    """
    lines = {position: text for position, text in lines.items() if text.strip()}
    if not lines:
        raise ValidationError("Enter some text")
    for position, text in lines.items():
        if position not in POSITIONS:
            raise ValidationError(f"Unknown position {position}")
        _check_text(text)
    writer = _clone(source)
    indexes = parse_pages(pages, source.page_count)
    today = datetime.now().strftime("%m/%d/%Y")
    last = start + len(indexes) - 1

    for label in labels or []:
        _check_text(label)
    for number, index in enumerate(indexes, start=start):
        if labels:
            number = labels[number - start]

        def draw(pdf, width, height, number=number):
            pdf.setFont(FONT, font_size)
            pdf.setFillColorRGB(0.1, 0.1, 0.1)
            for position, template in lines.items():
                edge, side = POSITIONS[position]
                text = (
                    template.replace("{pages}", str(last)).replace("{page}", str(number)).replace("{date}", today)
                )
                y = height - margin - font_size * 0.72 if edge == "top" else margin
                if side == "left":
                    pdf.drawString(margin, y, text)
                elif side == "right":
                    pdf.drawRightString(width - margin, y, text)
                else:
                    pdf.drawCentredString(width / 2, y, text)

        _stamp(writer.pages[index], draw)
    return _finish(writer, suffix)


def watermark(
    source: Source,
    *,
    text: str = "",
    image: bytes | None = None,
    opacity: float = 0.2,
    angle: float = 45,
    scale: float = 0.6,
    color: str = "#808080",
    pages: str = "",
) -> ToolResult:
    """Centre a text or image mark on each page. `scale` is its share of the
    page width (or diagonal, when tilted)."""
    if not text.strip() and image is None:
        raise ValidationError("Enter the watermark text or choose an image")
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
        raise ValidationError("Colour must look like #808080")
    picture = None
    if image is not None:
        try:
            loaded = Image.open(io.BytesIO(image))
            if loaded.width * loaded.height > MAX_IMAGE_PIXELS:
                raise ValidationError("The watermark image is too large")
            picture = ImageReader(loaded.convert("RGBA"))
        except ValidationError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ValidationError("The watermark image could not be read. Use a PNG or JPEG.") from exc
    else:
        text = text.strip()
        _check_text(text)
    rgb = tuple(int(color[i : i + 2], 16) / 255 for i in (1, 3, 5))

    def draw(pdf, width, height):
        radians = math.radians(angle)
        span = abs(width * math.cos(radians)) + abs(height * math.sin(radians))
        length = min(span, math.hypot(width, height)) * scale
        pdf.translate(width / 2, height / 2)
        pdf.rotate(angle)
        pdf.setFillAlpha(opacity)
        if picture is not None:
            image_w, image_h = picture.getSize()
            shown_h = length * image_h / image_w
            pdf.drawImage(picture, -length / 2, -shown_h / 2, length, shown_h, mask="auto")
        else:
            size = min(length / max(stringWidth(text, "Helvetica-Bold", 1), 0.01), height / 3)
            pdf.setFont("Helvetica-Bold", size)
            pdf.setFillColorRGB(*rgb, alpha=opacity)
            pdf.drawCentredString(0, -size * 0.35, text)

    writer = _clone(source)
    for index in parse_pages(pages, source.page_count):
        _stamp(writer.pages[index], draw)
    return _finish(writer, "-watermarked")


# -- security ----------------------------------------------------------------


def protect(
    source: Source,
    *,
    open_password: str = "",
    owner_password: str = "",
    allow_print: bool = True,
    allow_copy: bool = True,
    allow_edit: bool = True,
) -> ToolResult:
    restricted = not (allow_print and allow_copy and allow_edit)
    if not open_password and not owner_password:
        raise ValidationError("Enter a password")
    if restricted and not owner_password:
        raise ValidationError("Set a permissions password, so the limits can be lifted later")
    if restricted and owner_password == open_password:
        raise ValidationError("The permissions password must differ from the opening password")
    P = UserAccessPermissions
    allowed = P.all()
    if not allow_print:
        allowed &= ~(P.PRINT | P.PRINT_TO_REPRESENTATION)
    if not allow_copy:
        allowed &= ~P.EXTRACT
    if not allow_edit:
        allowed &= ~(P.MODIFY | P.ADD_OR_MODIFY | P.FILL_FORM_FIELDS | P.ASSEMBLE_DOC)

    writer = _clone(source)
    finalise(writer)
    writer.encrypt(
        user_password=open_password,
        owner_password=owner_password or None,
        permissions_flag=allowed,
        algorithm="AES-256",
    )
    return ToolResult(_save(writer), "-protected", page_count=source.page_count)


def unlock(data: bytes, password: str, name: str = "document") -> ToolResult:
    """Remove protection from a document whose password the caller knows."""
    try:
        reader = PdfReader(io.BytesIO(data))
        if not reader.is_encrypted:
            raise ValidationError(f"{name} is not password protected")
        opens_freely = reader.decrypt("") != PasswordType.NOT_DECRYPTED
        reader = PdfReader(io.BytesIO(data))
        match = reader.decrypt(password)
        if match == PasswordType.NOT_DECRYPTED:
            raise ValidationError("That password is not correct")
        # Anyone can open this one; what the password guards is the right to
        # change it, so opening it proves nothing.
        if opens_freely and match != PasswordType.OWNER_PASSWORD:
            raise ValidationError("This file is locked against changes. Enter its permissions password.")
        writer = PdfWriter(clone_from=reader)
        return _finish(writer, "-unlocked")
    except ValidationError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ValidationError(f"{name} could not be unlocked. The file may be damaged.") from exc


# -- flatten -----------------------------------------------------------------


def flatten(source: Source) -> ToolResult:
    """Turn filled form fields and comments into ordinary page content."""
    writer = _clone(source)
    _fill_missing_appearances(writer)
    burned = 0
    for page in writer.pages:
        annotations = page.get("/Annots")
        if annotations is None:
            continue
        kept = ArrayObject()
        commands: list[str] = []
        forms: dict[str, object] = {}
        for reference in annotations.get_object():
            annotation = reference.get_object()
            subtype = annotation.get("/Subtype")
            if subtype == "/Link":
                kept.append(reference)
                continue
            # Hidden and no-view marks are invisible; they must not appear now.
            if subtype == "/Popup" or int(annotation.get("/F", 0)) & (2 | 32):
                continue
            appearance = _normal_appearance(annotation)
            if appearance is None:
                if subtype == "/Widget":
                    if _has_value(annotation):
                        raise ValidationError(
                            "A filled field has no printable appearance. Open and save the file in a PDF reader, "
                            "then flatten it again."
                        )
                    continue
                kept.append(reference)
                continue
            matrix = _appearance_matrix(annotation, appearance.get_object())
            if matrix is None:
                continue
            name = f"/FlatXO{len(forms)}"
            forms[name] = appearance
            commands.append("q " + " ".join(f"{v:.5f}" for v in matrix) + f" cm {name} Do Q")
            burned += 1
        if commands:
            _append_content(writer, page, "\n".join(commands), forms)
        page[NameObject("/Annots")] = kept
    if "/AcroForm" in writer._root_object:
        del writer._root_object["/AcroForm"]
    return _finish(
        writer, "-flattened", None if burned else "This document had no filled fields or comments to flatten."
    )


def _inherited(annotation, key: str):
    node = annotation
    while node is not None:
        if key in node:
            return node[key]
        parent = node.get("/Parent")
        node = parent.get_object() if parent is not None else None
    return None


def _has_value(annotation) -> bool:
    return str(_inherited(annotation, "/V") or "") not in ("", "/Off")


def _fill_missing_appearances(writer: PdfWriter) -> None:
    form = writer._root_object.get("/AcroForm")
    if form is None:
        return
    # pypdf's BooleanObject is truthy even when it holds False.
    stale = getattr(form.get_object().get("/NeedAppearances"), "value", False)
    for page in writer.pages:
        values = {}
        for reference in page.get("/Annots", ArrayObject()).get_object():
            annotation = reference.get_object()
            if annotation.get("/Subtype") != "/Widget" or _inherited(annotation, "/FT") not in ("/Tx", "/Ch"):
                continue
            if _has_value(annotation) and (stale or _normal_appearance(annotation) is None):
                names = []
                node = annotation
                while node is not None:
                    if "/T" in node:
                        names.insert(0, str(node["/T"]))
                    parent = node.get("/Parent")
                    node = parent.get_object() if parent is not None else None
                values[".".join(names)] = str(_inherited(annotation, "/V"))
        if values:
            try:
                writer.update_page_form_field_values(page, values, auto_regenerate=False)
            except Exception:  # noqa: BLE001 -- flatten() reports what is still missing
                logger.warning("Could not draw form field appearances", exc_info=True)


def _normal_appearance(annotation):
    appearances = annotation.get("/AP")
    normal = appearances.get_object().raw_get("/N") if appearances and "/N" in appearances.get_object() else None
    if normal is None:
        return None
    if isinstance(normal.get_object(), StreamObject):
        return normal
    state = annotation.get("/AS")
    states = normal.get_object()
    return states.raw_get(state) if state in states else None


def _appearance_matrix(annotation, stream) -> tuple[float, ...] | None:
    """The placement a reader uses: the form's bounding box onto /Rect."""
    x0, y0, x1, y1 = (float(v) for v in stream.get("/BBox", (0, 0, 1, 1)))
    a, b, c, d, e, f = (float(v) for v in stream.get("/Matrix", (1, 0, 0, 1, 0, 0)))
    corners = [(a * x + c * y + e, b * x + d * y + f) for x in (x0, x1) for y in (y0, y1)]
    left, right = min(p[0] for p in corners), max(p[0] for p in corners)
    low, high = min(p[1] for p in corners), max(p[1] for p in corners)
    rect = [float(v) for v in annotation["/Rect"]]
    rx0, rx1 = sorted((rect[0], rect[2]))
    ry0, ry1 = sorted((rect[1], rect[3]))
    if right - left <= 0 or high - low <= 0:
        return None
    sx, sy = (rx1 - rx0) / (right - left), (ry1 - ry0) / (high - low)
    return sx, 0, 0, sy, rx0 - left * sx, ry0 - low * sy


def _append_content(writer: PdfWriter, page, commands: str, forms: dict[str, object]) -> None:
    resources = DictionaryObject(page.get("/Resources", DictionaryObject()).get_object())
    objects = DictionaryObject(resources.get("/XObject", DictionaryObject()).get_object())
    for name, form in forms.items():
        stream = form.get_object()
        stream[NameObject("/Type")] = NameObject("/XObject")
        stream[NameObject("/Subtype")] = NameObject("/Form")
        objects[NameObject(name)] = getattr(stream, "indirect_reference", None) or writer._add_object(stream)
    resources[NameObject("/XObject")] = objects
    page[NameObject("/Resources")] = resources

    def stream(text: str):
        content = DecodedStreamObject()
        content.set_data(text.encode("latin-1"))
        return writer._add_object(content)

    existing = page.get("/Contents")
    parts = ArrayObject()
    if existing is not None:
        raw = page.raw_get("/Contents")
        body = list(existing.get_object()) if isinstance(existing.get_object(), ArrayObject) else [raw]
        # Fence the page's own drawing off, so its last transform cannot move ours.
        parts.extend([stream("q\n"), *body, stream("\nQ\n")])
    parts.append(stream(commands + "\n"))
    page[NameObject("/Contents")] = parts


# -- compress ----------------------------------------------------------------

COMPRESSION = {"light": (2600, 85), "balanced": (1800, 70), "strong": (1200, 50)}


def compress(source: Source, level: str = "balanced") -> ToolResult:
    if level not in COMPRESSION:
        raise ValidationError("Unknown compression level")
    longest, quality = COMPRESSION[level]
    writer = _squeezed(source, longest, quality)
    try:
        ensure_info(writer)
        writer.compress_identical_objects(remove_identicals=True, remove_orphans=True)
    except Exception:  # noqa: BLE001 -- pypdf trips on some files' numbering, half way through
        logger.info("Repeated objects left in", exc_info=True)
        writer = _squeezed(source, longest, quality)
    result = _finish(writer, "-compressed")
    if len(result.data) >= len(source.data):
        return ToolResult(
            source.data,
            "-compressed",
            page_count=source.page_count,
            notice="This file is already as small as this level can make it, so it is unchanged.",
        )
    return result


def _squeezed(source: Source, longest: int, quality: int) -> PdfWriter:
    writer = _clone(source)
    for item in list(writer._objects):
        if isinstance(item, StreamObject) and item.get("/Subtype") == "/Image":
            try:
                _shrink_image(item, longest, quality)
            except Exception:  # noqa: BLE001 -- an image we cannot re-encode stays as it was
                logger.info("Image left uncompressed", exc_info=True)
    for page in writer.pages:
        page.compress_content_streams()
    return writer


def _shrink_image(stream: StreamObject, longest: int, quality: int) -> None:
    """Downscale and re-encode one image in place, if that makes it smaller.

    Only plain 8-bit grey and RGB images are touched. Masks, palettes, CMYK and
    1-bit scans would change appearance, or grow, as JPEG.
    """
    if getattr(stream.get("/ImageMask"), "value", False) or "/Decode" in stream or int(stream.get("/BitsPerComponent", 8)) != 8:
        return
    if isinstance(stream.get("/Mask"), ArrayObject):
        return
    width, height = int(stream["/Width"]), int(stream["/Height"])
    if width * height > MAX_IMAGE_PIXELS or width * height < 10_000:
        return
    space = stream.get("/ColorSpace")
    space = space.get_object() if space is not None else None
    if isinstance(space, ArrayObject) and space[0] == "/ICCBased":
        channels = int(space[1].get_object().get("/N", 0))
    else:
        channels = {"/DeviceGray": 1, "/DeviceRGB": 3}.get(str(space), 0)
    mode = {1: "L", 3: "RGB"}.get(channels)
    if mode is None:
        return

    filters = stream.get("/Filter")
    filters = filters.get_object() if filters is not None else None
    chain = [str(f) for f in filters] if isinstance(filters, ArrayObject) else [str(filters)] if filters else []
    lossless = {"/FlateDecode", "/LZWDecode", "/RunLengthDecode", "/ASCII85Decode", "/ASCIIHexDecode"}
    raw = stream._data
    if chain and chain[-1] == "/DCTDecode" and set(chain[:-1]) <= lossless:
        picture = Image.open(io.BytesIO(stream.get_data()))
        if picture.mode != mode:
            return
    elif set(chain) <= lossless:
        pixels = stream.get_data()
        if len(pixels) < width * height * channels:
            return
        picture = Image.frombytes(mode, (width, height), pixels[: width * height * channels])
    else:
        return

    picture.thumbnail((longest, longest), Image.LANCZOS)
    encoded = io.BytesIO()
    picture.save(encoded, "JPEG", quality=quality, optimize=True)
    if encoded.tell() >= len(raw):
        return
    stream._data = encoded.getvalue()
    if hasattr(stream, "decoded_self"):
        stream.decoded_self = None
    stream[NameObject("/Filter")] = NameObject("/DCTDecode")
    stream[NameObject("/Width")] = NumberObject(picture.width)
    stream[NameObject("/Height")] = NumberObject(picture.height)
    for key in ("/DecodeParms", "/DL"):
        if key in stream:
            del stream[key]


# -- metadata ----------------------------------------------------------------


def edit_metadata(source: Source, changes: dict[str, str]) -> ToolResult:
    writer = _clone(source)
    finalise(writer, changes=changes)
    return ToolResult(_save(writer), "-details", page_count=source.page_count)


def safe_name(name: str) -> str:
    cleaned = re.sub(r"[^\w .()-]+", "_", name, flags=re.UNICODE).strip(" ._")
    return cleaned[:80] or "document"

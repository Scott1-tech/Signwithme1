"""Tools that put something at a place on a page: filling and signing, adding
text and pictures, creating form fields, redacting, stamping and bookmarking.

Every position arrives in points from the top left of the page as displayed,
which is what the browser draws. pdf_tools holds the one conversion to page
space.
"""
from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass

from PIL import Image
from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject,
    BooleanObject,
    DecodedStreamObject,
    DictionaryObject,
    FloatObject,
    NameObject,
    NumberObject,
    TextStringObject,
)
from reportlab.lib.utils import ImageReader, simpleSplit
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas

from app.core.exceptions import ValidationError
from app.services import pdf_images, pdf_scan, pdf_text
from app.services.pdf_tools import (
    FONT,
    MAX_IMAGE_PIXELS,
    ZIP_TYPE,
    Source,
    ToolResult,
    _check_text,
    _choices,
    _clone,
    _field_name,
    _finish,
    _inherited,
    _on_state,
    _rotation,
    _save,
    _shown_size,
    _stamp,
    _subset,
    _to_page,
    _widget_kind,
    add_text,
    flatten,
)

BOLD = "Helvetica-Bold"
LEADING = 1.2
# Where a browser puts the first baseline of 1.2-spaced Helvetica, so text
# lands where it was seen on screen.
ASCENT = 0.946


@dataclass
class Item:
    page: int
    kind: str  # text | image | check | cross | box | highlight
    x: float
    y: float
    w: float
    h: float
    text: str = ""
    size: float = 12
    color: str = "#111827"
    bold: bool = False
    image: int = 0


# -- drawing -----------------------------------------------------------------


def _rgb(color: str) -> tuple[float, float, float]:
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
        raise ValidationError("Colour must look like #111827")
    return tuple(int(color[i : i + 2], 16) / 255 for i in (1, 3, 5))  # type: ignore[return-value]


def _load_image(data: bytes) -> ImageReader:
    try:
        loaded = Image.open(io.BytesIO(data))
        if loaded.width * loaded.height > MAX_IMAGE_PIXELS:
            raise ValidationError("That picture is too large")
        return ImageReader(loaded.convert("RGBA"))
    except ValidationError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ValidationError("A picture could not be read. Use a PNG or JPEG.") from exc


def _draw_item(pdf, item: Item, height: float, pictures: list[ImageReader]) -> None:
    bottom = height - item.y - item.h
    red, green, blue = _rgb(item.color)
    pdf.saveState()
    pdf.setFillColorRGB(red, green, blue)
    pdf.setStrokeColorRGB(red, green, blue)
    if item.kind == "text":
        pdf.setFont(BOLD if item.bold else FONT, item.size)
        for number, line in enumerate(item.text.splitlines()):
            pdf.drawString(item.x, height - item.y - item.size * (ASCENT + LEADING * number), line)
    elif item.kind == "image":
        pdf.drawImage(
            pictures[item.image], item.x, bottom, item.w, item.h, mask="auto", preserveAspectRatio=True, anchor="c"
        )
    elif item.kind == "highlight":
        pdf.setFillAlpha(0.35)
        pdf.rect(item.x, bottom, item.w, item.h, stroke=0, fill=1)
    elif item.kind == "box":
        pdf.setLineWidth(1.5)
        pdf.rect(item.x, bottom, item.w, item.h, stroke=1, fill=0)
    else:
        side = min(item.w, item.h)
        left, low = item.x + (item.w - side) / 2, bottom + (item.h - side) / 2
        strokes = {
            "check": [(0.15, 0.5, 0.4, 0.2), (0.4, 0.2, 0.88, 0.85)],
            "cross": [(0.18, 0.18, 0.82, 0.82), (0.18, 0.82, 0.82, 0.18)],
        }[item.kind]
        pdf.setLineWidth(max(side * 0.12, 0.8))
        pdf.setLineCap(1)
        for x0, y0, x1, y1 in strokes:
            pdf.line(left + x0 * side, low + y0 * side, left + x1 * side, low + y1 * side)
    pdf.restoreState()


def _draw_items(writer: PdfWriter, items: list[Item], images: list[bytes]) -> None:
    pictures = [_load_image(data) for data in images]
    pages: dict[int, list[Item]] = {}
    for item in items:
        if not 1 <= item.page <= len(writer.pages):
            raise ValidationError(f"Page {item.page} does not exist")
        if item.kind == "image" and not 0 <= item.image < len(pictures):
            raise ValidationError("A picture is missing. Add it again.")
        if item.kind == "text":
            _check_text(item.text)
        pages.setdefault(item.page - 1, []).append(item)
    for index, group in pages.items():

        def draw(pdf, _width, height, group=group):
            for item in group:
                _draw_item(pdf, item, height, pictures)

        _stamp(writer.pages[index], draw)


def add_items(
    source: Source, items: list[Item], images: list[bytes], changes: list[pdf_text.Change] | None = None
) -> ToolResult:
    if not items and not changes:
        raise ValidationError("Change some text, or add something to the page first")
    writer = _clone(source)
    # Words first: the lines were numbered before anything was added.
    notice = None
    if changes:
        typed, scanned = pdf_scan.separate(changes)
        scan = pdf_scan.prepare(source, scanned)
        notice = pdf_text.change_text(writer, typed, scan.erase)
        scan.draw(writer)
        notice = " ".join(filter(None, (notice, scan.notice))) or None
    _draw_items(writer, items, images)
    return _finish(writer, "-edited", notice)


# -- form fields -------------------------------------------------------------


def _literal(text: str) -> bytes:
    raw = text.encode("cp1252")
    return b"(" + re.sub(rb"([\\()])", rb"\\\1", raw) + b")"


def _fonts() -> DictionaryObject:
    def font(name: str, encoding: str | None = None) -> DictionaryObject:
        entry = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject(name),
            }
        )
        if encoding:
            entry[NameObject("/Encoding")] = NameObject(encoding)
        return entry

    return DictionaryObject(
        {
            NameObject("/Helv"): font("/Helvetica", "/WinAnsiEncoding"),
            NameObject("/ZaDb"): font("/ZapfDingbats"),
        }
    )


def _color_command(values, fill: bool) -> str:
    operator = {1: "g", 3: "rg", 4: "k"}.get(len(values or []))
    if operator is None:
        return ""
    return " ".join(f"{float(v):.3f}" for v in values) + f" {operator if fill else operator.upper()}\n"


def _appearance(writer: PdfWriter, widget, body) -> None | object:
    """One appearance stream: background, border, then whatever `body` draws.

    `body(width, height)` works upright; the matrix turns the result to match
    the field's /R, which is how a field reads correctly on a rotated page.
    """
    rect = [float(v) for v in widget["/Rect"]]
    outer_w, outer_h = abs(rect[2] - rect[0]), abs(rect[3] - rect[1])
    look = widget.get("/MK")
    look = look.get_object() if look is not None else DictionaryObject()
    turn = int(look.get("/R", 0)) % 360
    width, height = (outer_h, outer_w) if turn in (90, 270) else (outer_w, outer_h)
    paint = b"q\n"
    background = _color_command(look.get("/BG"), True)
    if background:
        paint += f"{background}0 0 {width:.2f} {height:.2f} re f\n".encode()
    border = _color_command(look.get("/BC"), False)
    if border:
        paint += f"{border}1 w 0.5 0.5 {width - 1:.2f} {height - 1:.2f} re S\n".encode()
    stream = DecodedStreamObject()
    stream.set_data(paint + body(width, height) + b"\nQ")
    matrix = {
        0: (1, 0, 0, 1, 0, 0),
        90: (0, 1, -1, 0, outer_w, 0),
        180: (-1, 0, 0, -1, outer_w, outer_h),
        270: (0, -1, 1, 0, 0, outer_h),
    }.get(turn, (1, 0, 0, 1, 0, 0))
    stream.update(
        {
            NameObject("/Type"): NameObject("/XObject"),
            NameObject("/Subtype"): NameObject("/Form"),
            NameObject("/BBox"): ArrayObject(FloatObject(v) for v in (0, 0, width, height)),
            NameObject("/Matrix"): ArrayObject(FloatObject(v) for v in matrix),
            NameObject("/Resources"): DictionaryObject({NameObject("/Font"): _fonts()}),
        }
    )
    return writer._add_object(stream)


def _text_body(widget, text: str):
    """Draw a field's value the way a reader would: aligned, wrapped or combed."""
    flags = int(_inherited(widget, "/Ff") or 0)
    limit = int(_inherited(widget, "/MaxLen") or 0)
    align = int(_inherited(widget, "/Q") or 0)
    style = str(_inherited(widget, "/DA") or "")
    found = re.search(r"([\d.]+)\s+Tf", style)
    asked = float(found.group(1)) if found else 0.0
    found = re.search(r"((?:[\d.]+\s+){1,4}(?:g|rg|k))\b", style)
    color = found.group(1) if found else "0 g"
    multiline = bool(flags & (1 << 12))
    comb = bool(flags & (1 << 24)) and limit > 0 and not multiline

    def body(width: float, height: float) -> bytes:
        inner = max(width - 4, 1)
        lines = text.splitlines() or [""]
        if multiline:
            size = asked or 11.0
            wrapped = simpleSplit(text, FONT, size, inner)
            while not asked and size > 5 and len(wrapped) * size * LEADING > height - 4:
                size -= 0.5
                wrapped = simpleSplit(text, FONT, size, inner)
            lines, top = wrapped, height - 2 - size * ASCENT
        else:
            lines = [" ".join(lines)]
            size = asked or max(min(height * 0.7, 12.0), 4.0)
            wide = stringWidth(lines[0], FONT, size)
            if wide > inner and not comb:
                size = max(size * inner / wide, 4.0)
            top = (height - size) / 2 + size * 0.24
        out = f"1 1 {width - 2:.2f} {height - 2:.2f} re W n BT {color} /Helv {size:.2f} Tf\n".encode()
        if comb:
            cell = width / limit
            spots = [
                (cell * (i + 0.5) - stringWidth(char, FONT, size) / 2, top, char)
                for i, char in enumerate(lines[0][:limit])
            ]
        else:
            spots = []
            for number, line in enumerate(lines):
                free = inner - stringWidth(line, FONT, size)
                spots.append((2 + free * {1: 0.5, 2: 1}.get(align, 0), top - number * size * LEADING, line))
        for x, y, piece in spots:
            out += f"1 0 0 1 {x:.2f} {y:.2f} Tm ".encode() + _literal(piece) + b" Tj\n"
        return out + b"ET"

    return body


def _tick_body(width: float, height: float) -> bytes:
    side = min(width, height)
    x, y = (width - side) / 2, (height - side) / 2
    return (
        f"0 G {max(side * 0.12, 0.8):.2f} w 1 J 1 j {x + side * 0.2:.2f} {y + side * 0.5:.2f} m "
        f"{x + side * 0.42:.2f} {y + side * 0.24:.2f} l {x + side * 0.82:.2f} {y + side * 0.8:.2f} l S"
    ).encode()


def _value_holder(widget):
    """The dictionary a field keeps its value in: the one that has the name."""
    node = widget
    while "/T" not in node and "/Parent" in node:
        node = node["/Parent"].get_object()
    return node


def _write_values(writer: PdfWriter, values: dict[str, str]) -> None:
    known = set()
    for page in writer.pages:
        for reference in page.get("/Annots", ArrayObject()).get_object():
            widget = reference.get_object()
            if widget.get("/Subtype") != "/Widget":
                continue
            name, kind = _field_name(widget), _widget_kind(widget)
            if name not in values or kind is None or int(_inherited(widget, "/Ff") or 0) & 1:
                continue
            known.add(name)
            value, holder = values[name], _value_holder(widget)
            if kind in ("checkbox", "radio"):
                state = _on_state(widget)
                if state is None:
                    state = "/Yes"
                    looks = {"/Yes": _appearance(writer, widget, _tick_body), "/Off": _appearance(writer, widget, lambda w, h: b"")}
                    widget[NameObject("/AP")] = DictionaryObject(
                        {NameObject("/N"): DictionaryObject({NameObject(k): v for k, v in looks.items()})}
                    )
                holder[NameObject("/V")] = NameObject(value if value.startswith("/") else "/Off")
                widget[NameObject("/AS")] = NameObject(state if value == state else "/Off")
                continue
            limit = int(_inherited(widget, "/MaxLen") or 0)
            if kind == "text" and limit and len(value) > limit:
                raise ValidationError(f'"{name}" holds at most {limit} characters')
            _check_text(value)
            shown = dict(_choices(widget)).get(value, value) if kind == "choice" else value
            holder[NameObject("/V")] = TextStringObject(value)
            if "/I" in holder:
                del holder["/I"]
            widget[NameObject("/AP")] = DictionaryObject(
                {NameObject("/N"): _appearance(writer, widget, _text_body(widget, shown))}
            )
    missing = set(values) - known
    if missing:
        raise ValidationError(f'There is no field called "{sorted(missing)[0]}" to fill in')
    form = writer._root_object["/AcroForm"].get_object()
    # Every changed field now has its own drawing. XFA is a second copy of the
    # form that some readers prefer; left in, it would still show the old values.
    form[NameObject("/NeedAppearances")] = BooleanObject(False)
    if "/XFA" in form:
        del form["/XFA"]


def fill_and_sign(
    source: Source, values: dict[str, str], items: list[Item], images: list[bytes], *, lock: bool = True
) -> ToolResult:
    if not values and not items:
        raise ValidationError("Fill in a field, or add text or a signature first")
    if values and source.reader.trailer["/Root"].get("/AcroForm") is None:
        raise ValidationError("This document has no form fields")
    writer = _clone(source)
    if values:
        _write_values(writer, values)
    if lock:
        # Flattened before drawing, so a signature sits on top of the answers.
        flat = flatten(Source(source.reader, _save(writer), source.name))
        writer = PdfWriter(clone_from=io.BytesIO(flat.data))
    _draw_items(writer, items, images)
    signed = any(item.kind == "image" for item in items)
    return _finish(writer, "-signed" if signed else "-filled")


@dataclass
class NewField:
    page: int
    kind: str  # text | multiline | checkbox | dropdown
    name: str
    x: float
    y: float
    w: float
    h: float
    options: list[str]
    required: bool = False


def create_fields(source: Source, fields: list[NewField]) -> ToolResult:
    if not fields:
        raise ValidationError("Draw at least one field")
    writer = _clone(source)
    root = writer._root_object
    form = root.get("/AcroForm")
    if form is None:
        form = DictionaryObject()
        root[NameObject("/AcroForm")] = writer._add_object(form)
    form = form.get_object()
    if "/XFA" in form:
        del form["/XFA"]
    existing = form.get("/Fields")
    listed = ArrayObject(existing.get_object()) if existing is not None else ArrayObject()
    resources = DictionaryObject(form["/DR"].get_object()) if "/DR" in form else DictionaryObject()
    fonts = _fonts()
    if "/Font" in resources:
        fonts.update(resources["/Font"].get_object())
    resources[NameObject("/Font")] = fonts
    form[NameObject("/DR")] = resources
    if "/DA" not in form:
        form[NameObject("/DA")] = TextStringObject("/Helv 0 Tf 0 g")

    taken = {str(entry.get_object().get("/T", "")) for entry in listed}
    for number, field in enumerate(fields, start=1):
        if not 1 <= field.page <= len(writer.pages):
            raise ValidationError(f"Page {field.page} does not exist")
        page = writer.pages[field.page - 1]
        base = field.name.replace(".", "_").strip() or f"Field {number}"
        name, copy = base, 2
        while name in taken:
            name, copy = f"{base} {copy}", copy + 1
        taken.add(name)

        _, shown_h = _shown_size(page)
        a, b, c, d, e, f = _to_page(page)
        corners = [
            (a * x + c * y + e, b * x + d * y + f)
            for x, y in ((field.x, shown_h - field.y), (field.x + field.w, shown_h - field.y - field.h))
        ]
        xs, ys = sorted(p[0] for p in corners), sorted(p[1] for p in corners)
        look = DictionaryObject({NameObject("/BC"): ArrayObject(FloatObject(v) for v in (0.45, 0.5, 0.56))})
        if _rotation(page):
            look[NameObject("/R")] = NumberObject(_rotation(page))
        widget = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Annot"),
                NameObject("/Subtype"): NameObject("/Widget"),
                NameObject("/T"): TextStringObject(name),
                NameObject("/F"): NumberObject(4),
                NameObject("/P"): page.indirect_reference,
                NameObject("/Rect"): ArrayObject(FloatObject(v) for v in (xs[0], ys[0], xs[1], ys[1])),
                NameObject("/MK"): look,
            }
        )
        flags = 2 if field.required else 0
        if field.kind == "checkbox":
            look[NameObject("/CA")] = TextStringObject("4")
            widget[NameObject("/FT")] = NameObject("/Btn")
            widget[NameObject("/V")] = widget[NameObject("/AS")] = NameObject("/Off")
            widget[NameObject("/DA")] = TextStringObject("/ZaDb 0 Tf 0 g")
            looks = {
                "/Yes": _appearance(writer, widget, _tick_body),
                "/Off": _appearance(writer, widget, lambda w, h: b""),
            }
            normal = DictionaryObject({NameObject(k): v for k, v in looks.items()})
        else:
            widget[NameObject("/DA")] = TextStringObject("/Helv 0 Tf 0 g")
            if field.kind == "dropdown":
                options = [option.strip() for option in field.options if option.strip()]
                if not options:
                    raise ValidationError(f'Add the choices for "{name}"')
                for option in options:
                    _check_text(option)
                widget[NameObject("/FT")] = NameObject("/Ch")
                widget[NameObject("/Opt")] = ArrayObject(TextStringObject(option) for option in options)
                flags |= 1 << 17
            else:
                widget[NameObject("/FT")] = NameObject("/Tx")
                flags |= (1 << 12) if field.kind == "multiline" else 0
            normal = _appearance(writer, widget, lambda w, h: b"")
        widget[NameObject("/Ff")] = NumberObject(flags)
        widget[NameObject("/AP")] = DictionaryObject({NameObject("/N"): normal})
        reference = writer._add_object(widget)
        annotations = page.get("/Annots")
        page[NameObject("/Annots")] = ArrayObject([*(annotations.get_object() if annotations else []), reference])
        listed.append(reference)
    form[NameObject("/Fields")] = listed
    return _finish(writer, "-form")


# -- redaction ---------------------------------------------------------------

REDACT_DPI = 200


@dataclass
class Box:
    page: int
    x: float
    y: float
    w: float
    h: float


def _squash(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().casefold()


def redact(source: Source, boxes: list[Box]) -> ToolResult:
    """Black out areas for good.

    Each touched page is rebuilt as a picture with the areas painted over, and
    the original page never enters the new file, so nothing is left underneath
    to select, search or recover. The same words are also taken out of the
    title, the other properties and the bookmarks.
    """
    if not boxes:
        raise ValidationError("Mark at least one area to redact")
    by_page: dict[int, list[Box]] = {}
    for box in boxes:
        if not 1 <= box.page <= source.page_count:
            raise ValidationError(f"Page {box.page} does not exist")
        by_page.setdefault(box.page - 1, []).append(box)

    secrets: set[str] = set()
    replacements = {}
    with pdf_images.opened(source.data) as document:
        for index, group in by_page.items():
            page = source.reader.pages[index]
            width, height = _shown_size(page)
            areas = [(box.x, box.y, box.x + box.w, box.y + box.h) for box in group]
            for text in pdf_images.text_under(document, index, page, areas):
                for line in text.splitlines():
                    line = _squash(line)
                    if len(line) >= 3:
                        secrets.add(line)
                    # Numbers identify people wherever they turn up.
                    secrets.update(word for word in line.split() if len(word) >= 5 and any(map(str.isdigit, word)))
            picture = pdf_images.render(document, index, REDACT_DPI).convert("RGB")
            scale_x, scale_y = picture.width / width, picture.height / height
            for x0, y0, x1, y1 in areas:
                # One pixel out on each side: a box edge must not leave a sliver.
                area = (int(x0 * scale_x) - 1, int(y0 * scale_y) - 1, int(x1 * scale_x) + 2, int(y1 * scale_y) + 2)
                picture.paste((0, 0, 0), area)
            packet = io.BytesIO()
            encoded = io.BytesIO()
            picture.save(encoded, "JPEG", quality=88, optimize=True)
            pdf = canvas.Canvas(packet, pagesize=(width, height))
            encoded.seek(0)
            pdf.drawImage(ImageReader(encoded), 0, 0, width, height)
            pdf.save()
            replacements[index] = PdfReader(packet).pages[0]

        remaining = [
            index + 1
            for index in range(source.page_count)
            if index not in by_page
            and any(secret in _squash(pdf_images.page_text(document, index)) for secret in secrets if len(secret) >= 4)
        ]

    def hide(text: str) -> bool:
        squashed = _squash(text)
        return any(secret in squashed for secret in secrets)

    writer = _subset(source, list(range(source.page_count)), replacements, hide)
    notice = None
    if remaining:
        where = ", ".join(map(str, remaining[:10])) + ("…" if len(remaining) > 10 else "")
        notice = f"Some of the text you redacted also appears on page {where}, where it is still readable."
    return ToolResult(_save(writer), "-redacted", page_count=source.page_count, notice=notice)


# -- Bates numbers and bookmarks ---------------------------------------------


def bates(
    sources: list[Source],
    *,
    prefix: str = "",
    suffix: str = "",
    start: int = 1,
    digits: int = 6,
    position: str = "bottom-right",
    font_size: float = 10,
) -> ToolResult:
    """Number pages in one sequence that runs across every file."""
    if not prefix.isprintable() or "{" in prefix + suffix:
        raise ValidationError("The prefix and suffix cannot contain { }")
    total = sum(source.page_count for source in sources)
    number = start
    outputs = []
    for source in sources:
        first = number
        # One stamp per page: the zero-padded number is not a page number.
        labels = [f"{prefix}{first + i:0{digits}d}{suffix}" for i in range(source.page_count)]
        outputs.append((source.name, labels, _stamp_labels(source, labels, position, font_size)))
        number += source.page_count
    notice = f"Numbered {outputs[0][1][0]} to {outputs[-1][1][-1]}."
    if len(outputs) == 1:
        return ToolResult(outputs[0][2], "-bates", page_count=total, notice=notice)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for index, (name, _, data) in enumerate(outputs, start=1):
            archive.writestr(f"{index:02d}-{name}-bates.pdf", data)
    return ToolResult(buffer.getvalue(), "-bates", ZIP_TYPE, page_count=len(outputs), notice=notice)


def _stamp_labels(source: Source, labels: list[str], position: str, font_size: float) -> bytes:
    # add_text already knows positions, margins and rotation; {page} is replaced
    # through the lookup, page by page.
    return add_text(source, {position: "{page}"}, suffix="", font_size=font_size, labels=labels).data


def _erase_outline(node: DictionaryObject) -> None:
    """Empty the old entries: unlinked alone, their titles would stay in the file."""
    waiting = [node]
    while waiting:
        entry = waiting.pop()
        if not isinstance(entry, DictionaryObject):
            continue  # a link to an entry the file does not have
        for key in ("/First", "/Next"):
            if key in entry:
                waiting.append(entry[key].get_object())
        # Emptied before its neighbours are visited, so a looped list ends.
        entry.clear()


def set_bookmarks(source: Source, entries: list[tuple[str, int, int]]) -> ToolResult:
    """Replace the bookmarks with (title, page number, level)."""
    writer = _clone(source)
    root = writer._root_object
    if "/Outlines" in root:
        outline = root["/Outlines"].get_object()
        if isinstance(outline, DictionaryObject):
            _erase_outline(outline)
        del root["/Outlines"]
    parents: list[object] = []
    for title, page, level in entries:
        if not title.strip():
            raise ValidationError("Every bookmark needs a title")
        if not 1 <= page <= source.page_count:
            raise ValidationError(f'"{title}" points to page {page}, which does not exist')
        level = min(level, len(parents))
        parent = parents[level - 1] if level else None
        parents[level:] = [writer.add_outline_item(title.strip(), page - 1, parent=parent)]
    if entries:
        root[NameObject("/PageMode")] = NameObject("/UseOutlines")
    return _finish(writer, "-bookmarked")



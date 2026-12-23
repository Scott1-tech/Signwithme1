"""Changing words on a scanned page.

A scan is a photograph, so there are no letters to edit. The page is read with
OCR, and a change paints paper colour over the old words and sets the new ones
in the closest matching font. Only the words that differ are replaced; words
after them are moved along as they were, as a piece of the picture.
"""
from __future__ import annotations

import io
import math
import re
import shutil
import statistics
import subprocess
import threading
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

from PIL import Image, ImageChops, ImageDraw, ImageFont
from pypdf import PdfWriter
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

from app.core.exceptions import ValidationError
from app.services import pdf_images, pdf_text
from app.services.pdf_text import Area, Change
from app.services.pdf_tools import Source, _stamp

DPI = 300
FIRST = 1_000_000  # line numbers of scanned lines start here
MAX_SCAN_PAGES = 10  # changed in one go; each has to be read again
_reading = threading.Lock()  # one at a time: it uses every core it can get


@dataclass
class Word:
    text: str
    box: tuple[int, int, int, int]  # pixels


@dataclass
class Line:
    words: list[Word]
    slope: float
    base: float  # baseline height, in pixels, at x = 0
    height: float
    look: Look | None = None

    @property
    def text(self) -> str:
        return " ".join(word.text for word in self.words)

    @property
    def box(self) -> tuple[int, int, int, int]:
        boxes = [word.box for word in self.words]
        return min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)


@dataclass
class Look:
    family: str
    bold: bool
    italic: bool
    size: float  # pixels
    ink: tuple[int, int, int]
    paper: tuple[int, int, int]


# -- reading -----------------------------------------------------------------


def _is_scan(document, index: int) -> bool:
    """Whether pictures make up most of the page."""
    page = document[index]
    try:
        left, bottom, right, top = page.get_cropbox()
        whole = max((right - left) * (top - bottom), 1)
        covered = 0.0
        for item in page.get_objects(filter=[3], max_depth=3):  # 3: image
            x0, y0, x1, y1 = item.get_bounds() if hasattr(item, "get_bounds") else item.get_pos()
            covered += max(min(x1, right) - max(x0, left), 0) * max(min(y1, top) - max(y0, bottom), 0)
        return covered > 0.5 * whole
    finally:
        page.close()


def _read(picture: Image.Image) -> list[Line]:
    if shutil.which("tesseract") is None:
        raise ValidationError("This page is a scan, and reading scans is not set up on this server")
    buffer = io.BytesIO()
    picture.convert("L").save(buffer, "PNG")
    try:
        with _reading:
            result = subprocess.run(  # noqa: S603 -- fixed arguments, no shell
                ["tesseract", "stdin", "stdout", "--dpi", str(DPI), "--psm", "3", "hocr"],  # noqa: S607
                input=buffer.getvalue(), capture_output=True, timeout=60, check=True,
            )
    except (subprocess.SubprocessError, OSError) as exc:
        raise ValidationError("The words on this scan could not be read") from exc
    return _parse(result.stdout)


def _parse(hocr: bytes) -> list[Line]:
    root = ET.fromstring(re.sub(rb"<!DOCTYPE[^>]*>", b"", hocr))
    lines: list[Line] = []
    sideways = 0
    for element in root.iter():
        kind = element.get("class", "")
        if kind not in ("ocr_line", "ocr_textfloat", "ocr_header", "ocr_caption"):
            continue
        title = element.get("title", "")
        if re.search(r"textangle (90|180|270)", title):
            sideways += 1
            continue
        words = []
        for item in element.iter():
            if item.get("class") != "ocrx_word":
                continue
            text = "".join(item.itertext()).strip()
            details = item.get("title", "")
            sure = float(_field(details, r"x_wconf (\d+)", "0"))
            # Marks, logos and photographs come back as low-confidence noise.
            if text and sure >= 40:
                words.append(Word(text, tuple(int(v) for v in re.search(r"bbox (\d+) (\d+) (\d+) (\d+)", details).groups())))
        if not words or not any(char.isalnum() for word in words for char in word.text):
            continue
        left, _, _, bottom = (int(v) for v in re.search(r"bbox (\d+) (\d+) (\d+) (\d+)", title).groups())
        slope, offset = (float(v) for v in _field(title, r"baseline (\S+ [^\s;]+)", "0 0").split())
        height = float(_field(title, r"x_size ([\d.]+)", "30"))
        lines += _columns(words, slope, bottom + offset - slope * left, height)
    if not lines and sideways:
        raise ValidationError("This scan is sideways. Turn it with Rotate first.")
    return lines


def _field(text: str, pattern: str, otherwise: str) -> str:
    found = re.search(pattern, text)
    return found.group(1) if found else otherwise


def _columns(words: list[Word], slope: float, base: float, height: float) -> list[Line]:
    """Words far apart are separate boxes on a form, not one line."""
    groups = [[words[0]]]
    for word in words[1:]:
        if word.box[0] - groups[-1][-1].box[2] > 1.2 * height:
            groups.append([])
        groups[-1].append(word)
    return [Line(group, slope, base, height) for group in groups]


# -- matching the look -------------------------------------------------------

_STYLES = [
    (family, bold, italic)
    for family in ("LiberationSans", "LiberationSerif", "LiberationMono", "Carlito", "DejaVuSans")
    for bold, italic in ((False, False), (True, False), (False, True))
]
_faces: dict[tuple, str | None] = {}


def _face(style: tuple[str, bool, bool]) -> str | None:
    if style not in _faces:
        path = pdf_text._family_file(*style)
        _faces[style] = str(path) if path else None
    return _faces[style]


def _colours(picture: Image.Image, line: Line) -> tuple[tuple[int, int, int], tuple[int, int, int], int]:
    """(ink, paper, brightness between them) around a line."""
    left, top, right, bottom = line.box
    area = picture.crop((max(left - 4, 0), max(top - 4, 0), right + 4, bottom + 4)).convert("RGB")
    if area.width * area.height > 60000:
        area.thumbnail((1500, 60))
    pixels = sorted(zip(area.convert("L").getdata(), area.getdata(), strict=True), key=lambda pair: pair[0])
    low, high = pixels[len(pixels) // 50][0], pixels[-len(pixels) // 50][0]
    middle = (low + high) // 2
    dark = [colour for grey, colour in pixels if grey <= middle] or [pixels[0][1]]
    light = [colour for grey, colour in pixels if grey > middle] or [pixels[-1][1]]
    # The strongest half of the ink; the rest is the soft edge of the letters.
    def typical(colours):
        return tuple(int(statistics.median(channel)) for channel in zip(*colours, strict=True))

    if len(dark) <= len(light):
        return typical(dark[: max(len(dark) // 2, 1)]), typical(light), middle
    return typical(light[len(light) // 2 :]), typical(dark), middle


def _look(picture: Image.Image, line: Line) -> Look:
    ink, paper, middle = _colours(picture, line)
    light_ink = sum(ink) > sum(paper)
    words = sorted(line.words, key=lambda word: -len(word.text))[:4]
    seen = []
    for word in words:
        crop = picture.crop(word.box).convert("L")
        seen.append(crop.point(lambda v: 255 if (v > middle) == light_ink else 0))
    best = None
    for style in _STYLES:
        path = _face(style)
        if path is None:
            continue
        font = ImageFont.truetype(path, 100)
        drawn = [font.getbbox(word.text) for word in words]
        # Size from the widths: boxes are cut tight to the ink on both sides.
        size = 100 * sum(w.box[2] - w.box[0] for w in words) / max(sum(b[2] - b[0] for b in drawn), 1)
        exact = ImageFont.truetype(path, max(size, 4))
        score = 0.0
        for word, mask in zip(words, seen, strict=True):
            x0, y0, x1, y1 = exact.getbbox(word.text)
            sample = Image.new("L", (max(int(x1 - x0), 1), max(int(y1 - y0), 1)))
            ImageDraw.Draw(sample).text((-x0, -y0), word.text, font=exact, fill=255)
            canvas = Image.new("L", mask.size)
            canvas.paste(sample, (0, 0))
            difference = ImageChops.difference(canvas, mask)
            score += sum(difference.resize((max(mask.width // 2, 1), max(mask.height // 2, 1)), Image.BOX).getdata()) / 255
            score += 0.5 * abs(sample.height - mask.height) * mask.width / 4
        if best is None or score < best[0]:
            best = (score, style, size)
    family, bold, italic, size = (*best[1], best[2]) if best else ("LiberationSans", False, False, line.height)
    return Look(family, bold, italic, size, ink, paper)


# -- what the editor shows ---------------------------------------------------


def _scan_lines(source: Source, number: int, *, looks: bool) -> tuple[Image.Image, list[Line], float]:
    with pdf_images.opened(source.data) as document:
        picture = pdf_images.render(document, number - 1, DPI).convert("RGB")
        page = document[number - 1]
        scale = picture.width / page.get_size()[0]
        page.close()
    lines = _read(picture)
    if looks:
        for line in lines:
            line.look = _look(picture, line)
    return picture, lines, scale


def list_lines(source: Source, number: int) -> tuple[list[dict], bool]:
    """The changeable lines of a page, and whether it had to be read as a scan."""
    found = pdf_text.list_text(source, number)
    with pdf_images.opened(source.data) as document:
        if not _is_scan(document, number - 1):
            return found, False
    _, lines, scale = _scan_lines(source, number, looks=True)
    for index, line in enumerate(lines):
        left, top, right, bottom = (value / scale for value in line.box)
        # Typed onto the scan: already listed, and better changed as real text.
        if any(o["x"] < (left + right) / 2 < o["x"] + o["w"] and o["y"] < (top + bottom) / 2 < o["y"] + o["h"] for o in found):
            continue
        look = line.look
        found.append(
            {
                "index": FIRST + index,
                "text": line.text,
                "x": left,
                "y": top,
                "w": right - left,
                "h": bottom - top,
                "baseline": (line.base + line.slope * line.box[0]) / scale,
                "size": look.size / scale,
                "angle": 0,
                "family": {"LiberationSerif": "serif", "LiberationMono": "mono"}.get(look.family, "sans"),
                "color": "#{:02x}{:02x}{:02x}".format(*look.ink),
                "bold": look.bold,
                "italic": look.italic,
            }
        )
    return found, True


# -- making the change -------------------------------------------------------


@dataclass
class _Edit:
    look: Look
    slope: float
    patches: list[Area]  # pixels
    text: str
    at: tuple[float, float]  # where the baseline of the new words starts
    moved: list[tuple[Image.Image, float, float]] = field(default_factory=list)
    moved_words: list[tuple[str, float, float, float]] = field(default_factory=list)


@dataclass
class Prepared:
    """Scan changes worked out in full, before the document is touched."""

    pages: dict[int, tuple[float, list[_Edit]]] = field(default_factory=dict)
    crowded: list[int] = field(default_factory=list)

    @property
    def erase(self) -> dict[int, list[Area]]:
        return {
            number: [tuple(value / scale for value in patch) for edit in edits for patch in edit.patches]
            for number, (scale, edits) in self.pages.items()
        }

    @property
    def notice(self) -> str | None:
        if not self.pages:
            return None
        text = "Changed words on a scan are typed over the picture, so they can look a little different."
        if self.crowded:
            text += f" On page {', '.join(map(str, self.crowded))} the new words are longer than the space. Check them."
        return text

    def draw(self, writer: PdfWriter) -> None:
        for number, (scale, edits) in self.pages.items():

            def paint(pdf, _width, height, scale=scale, edits=edits):
                for edit in edits:
                    pdf.setFillColorRGB(*(value / 255 for value in edit.look.paper))
                    for left, top, right, bottom in edit.patches:
                        pdf.rect(left / scale, height - bottom / scale, (right - left) / scale, (bottom - top) / scale, stroke=0, fill=1)
                for edit in edits:
                    for piece, x, y in edit.moved:
                        pdf.drawImage(ImageReader(piece), x / scale, height - (y + piece.height) / scale, piece.width / scale, piece.height / scale)
                    turn = -math.degrees(math.atan(edit.slope))
                    label = _registered(edit.look)
                    size = edit.look.size / scale
                    _write(pdf, edit.text, edit.at[0] / scale, height - edit.at[1] / scale, turn, label, size, edit.look.ink, 0)
                    for text, x, y, width in edit.moved_words:
                        natural = pdfmetrics.stringWidth(text, label, size) or 1
                        _write(pdf, text, x / scale, height - y / scale, turn, label, size * width / scale / natural, edit.look.ink, 3)

            _stamp(writer.pages[number - 1], paint)


def _write(pdf, text: str, x: float, y: float, turn: float, label: str, size: float, ink, mode: int) -> None:
    if not text:
        return
    pdf.saveState()
    pdf.translate(x, y)
    pdf.rotate(turn)
    line = pdf.beginText(0, 0)
    line.setFont(label, size)
    line.setFillColorRGB(*(value / 255 for value in ink))
    line.setTextRenderMode(mode)
    line.textOut(text)
    pdf.drawText(line)
    pdf.restoreState()


def _registered(look: Look) -> str:
    path = _face((look.family, look.bold, look.italic))
    if path is None:
        return "Helvetica-Bold" if look.bold else "Helvetica"
    label = f"scan-{look.family}-{int(look.bold)}{int(look.italic)}"
    if label not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(label, path))
    return label


def separate(changes: list[Change]) -> tuple[list[Change], list[Change]]:
    return [c for c in changes if c.index < FIRST], [c for c in changes if c.index >= FIRST]


def prepare(source: Source, changes: list[Change]) -> Prepared:
    prepared = Prepared()
    numbers = sorted({change.page for change in changes})
    if len(numbers) > MAX_SCAN_PAGES:
        raise ValidationError(f"Change up to {MAX_SCAN_PAGES} scanned pages at a time")
    for number in numbers:
        if not 1 <= number <= source.page_count:
            raise ValidationError(f"Page {number} does not exist")
        picture, lines, scale = _scan_lines(source, number, looks=False)
        edits = []
        for change in (c for c in changes if c.page == number):
            index = change.index - FIRST
            if index >= len(lines) or lines[index].text != change.old:
                raise ValidationError("The text to change was not found. Open the file again.")
            new = pdf_text._tidy(change.new)
            if new.split() == change.old.split():
                continue
            line = lines[index]
            line.look = _look(picture, line)
            edit, crowded = _plan(picture, line, new.split())
            edits.append(edit)
            if crowded and number not in prepared.crowded:
                prepared.crowded.append(number)
        if edits:
            prepared.pages[number] = (scale, edits)
    return prepared


def _has_ink(picture: Image.Image, look: Look, area: tuple[int, int, int, int]) -> bool:
    """Whether a line that got longer now runs over something."""
    if area[2] - area[0] < 3:
        return False
    paper, ink = (sum(colour) / 3 for colour in (look.paper, look.ink))
    grey = picture.crop(area).convert("L")
    marked = sum(1 for value in grey.getdata() if abs(value - paper) > 0.5 * abs(ink - paper))
    return marked > 0.01 * grey.width * grey.height


def _plan(picture: Image.Image, line: Line, new: list[str]) -> tuple[_Edit, bool]:
    words, look = line.words, line.look
    old = [word.text for word in words]
    head = 0
    while head < min(len(old), len(new)) and old[head] == new[head]:
        head += 1
    tail = 0
    while tail < min(len(old), len(new)) - head and old[-1 - tail] == new[-1 - tail]:
        tail += 1
    text = " ".join(new[head : len(new) - tail])
    label = _registered(look)
    glyphs = getattr(pdfmetrics.getFont(label).face, "charToGlyph", None)
    for char in text:
        if (glyphs is not None and ord(char) not in glyphs) or (glyphs is None and ord(char) > 255):
            raise ValidationError(f'The letter "{char}" is not available in a matching font')
    space = pdfmetrics.stringWidth(" ", label, look.size)
    width = pdfmetrics.stringWidth(text, label, look.size)

    gone = words[head : len(words) - tail]
    after = words[len(words) - tail :]
    if gone:
        start = float(gone[0].box[0])
    else:
        start = words[head - 1].box[2] + space if head else float(words[0].box[0])
    pad = max(2, round(0.06 * look.size))

    def patch(word: Word) -> Area:
        left, top, right, bottom = word.box
        return left - pad, top - pad, right + pad, bottom + pad

    edit = _Edit(look, line.slope, [patch(word) for word in gone], text, (start, line.base + line.slope * start))
    end = start + width if text else start - space
    if after:
        shift = end + space - after[0].box[0]
        room = after[0].box[0] - (gone[-1].box[2] if gone else start)
        # A small difference is taken up by the spaces, leaving the rest as is.
        if shift > 0.35 * max(space, room if gone else 0) or shift < -0.8 * space:
            for word in after:
                left, top, right, bottom = (round(value) for value in patch(word))
                left, top = max(left, 0), max(top, 0)
                edit.moved.append((picture.crop((left, top, right, bottom)), left + shift, top + line.slope * shift))
                x = word.box[0] + shift
                edit.moved_words.append((word.text, x, line.base + line.slope * x, word.box[2] - word.box[0]))
            edit.patches += [patch(word) for word in after]
            end = after[-1].box[2] + shift
    _, top, right, bottom = line.box
    return edit, end > 0.99 * picture.width or _has_ink(picture, look, (right + pad, top, round(end), bottom))

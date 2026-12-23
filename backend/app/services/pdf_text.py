"""Changing words that are already in a document.

The page's drawing instructions are edited in place, byte for byte: everything
that is not part of the change is written back exactly as it was. Within a
changed line, the letters before the change are not touched either; only what
follows is lifted out and set again from the point where the change begins.

New letters use the document's own font whenever the file contains them. Files
usually carry only the letters they use, so a missing one is taken from a font
of the same family and style, added to the document.
"""
from __future__ import annotations

import io
import math
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from pypdf import PdfReader, PdfWriter
from pypdf._codecs import adobe_glyphs, charset_encoding
from pypdf.generic import (
    ArrayObject,
    DecodedStreamObject,
    DictionaryObject,
    NameObject,
    StreamObject,
)
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from app.core.exceptions import ValidationError
from app.services.pdf_tools import Source, _shown_size, _to_shown, logger

Matrix = tuple[float, float, float, float, float, float]
IDENTITY: Matrix = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
SCAN_PAGES = 40


def _mul(m: Matrix, n: Matrix) -> Matrix:
    return (
        m[0] * n[0] + m[1] * n[2],
        m[0] * n[1] + m[1] * n[3],
        m[2] * n[0] + m[3] * n[2],
        m[2] * n[1] + m[3] * n[3],
        m[4] * n[0] + m[5] * n[2] + n[4],
        m[4] * n[1] + m[5] * n[3] + n[5],
    )


# -- reading drawing instructions --------------------------------------------


@dataclass
class Op:
    name: bytes
    args: list
    start: int
    end: int


class Name(bytes):
    pass


_SPACE = b"\x00\t\n\x0c\r "
_DELIMITER = b"()<>[]{}/%"
_WORD = re.compile(rb"[^\x00\t\n\x0c\r ()<>\[\]{}/%]+")
_ESCAPES = {b"n": b"\n", b"r": b"\r", b"t": b"\t", b"b": b"\b", b"f": b"\f"}


def read_ops(data: bytes) -> list[Op]:
    """Split a content stream into operators, remembering where each one is."""
    ops: list[Op] = []
    args: list = []
    first = None
    at, size = 0, len(data)
    while True:
        while at < size:
            if data[at] in _SPACE:
                at += 1
            elif data[at] == 0x25:  # % comment
                while at < size and data[at] not in b"\r\n":
                    at += 1
            else:
                break
        if at >= size:
            return ops
        begin = at
        char = data[at : at + 1]
        if char in b"([</" or char.isdigit() or char in b"+-.":
            value, at = _read_value(data, at)
            args.append(value)
            first = begin if first is None else first
            continue
        match = _WORD.match(data, at)
        if not match:
            at += 1
            continue
        at = match.end()
        word = match.group()
        if word in (b"true", b"false", b"null"):
            args.append(word)
            first = begin if first is None else first
            continue
        if word == b"BI":
            # An inline picture: raw bytes up to an EI standing on its own.
            stop = re.compile(rb"[\s]EI(?=[\s]|$)").search(data, at)
            at = stop.end() if stop else size
        ops.append(Op(word, args, begin if first is None else first, at))
        args, first = [], None


def _read_value(data: bytes, at: int):
    char = data[at : at + 1]
    if char == b"/":
        match = _WORD.match(data, at + 1)
        raw = match.group() if match else b""
        return Name(re.sub(rb"#([0-9a-fA-F]{2})", lambda m: bytes([int(m.group(1), 16)]), raw)), at + 1 + len(raw)
    if char == b"(":
        return _read_string(data, at)
    if data[at : at + 2] == b"<<":
        depth, begin = 0, at
        while at < len(data):
            pair = data[at : at + 2]
            if pair == b"<<":
                depth, at = depth + 1, at + 2
            elif pair == b">>":
                depth, at = depth - 1, at + 2
                if depth == 0:
                    break
            elif data[at] == 0x28:
                _, at = _read_string(data, at)
            else:
                at += 1
        return {"raw": data[begin:at]}, at
    if char == b"<":
        end = data.find(b">", at)
        end = len(data) if end < 0 else end
        digits = re.sub(rb"[^0-9a-fA-F]", b"", data[at + 1 : end])
        return bytes.fromhex((digits + b"0" * (len(digits) % 2)).decode()), end + 1
    if char == b"[":
        items, at = [], at + 1
        while at < len(data):
            if data[at] in _SPACE:
                at += 1
            elif data[at] == 0x5D:
                return items, at + 1
            elif data[at : at + 1] in b"([</" or data[at : at + 1].isdigit() or data[at] in b"+-.":
                item, at = _read_value(data, at)
                items.append(item)
            else:
                match = _WORD.match(data, at)
                at = match.end() if match else at + 1
        return items, at
    match = _WORD.match(data, at)
    word = match.group() if match else b"0"
    try:
        value = float(word)
    except ValueError:
        value = 0.0
    return value, at + max(len(word), 1)


def _read_string(data: bytes, at: int) -> tuple[bytes, int]:
    out, depth, at = bytearray(), 1, at + 1
    while at < len(data):
        char = data[at : at + 1]
        at += 1
        if char == b"\\":
            follow = data[at : at + 1]
            octal = re.compile(rb"[0-7]{1,3}").match(data, at)
            if octal:
                out.append(int(octal.group(), 8) & 255)
                at = octal.end()
            elif follow in (b"\r", b"\n"):
                at += 2 if data[at : at + 2] == b"\r\n" else 1
            else:
                out += _ESCAPES.get(follow, follow)
                at += 1
            continue
        if char == b"(":
            depth += 1
        elif char == b")":
            depth -= 1
            if depth == 0:
                break
        out += char
    return bytes(out), at


# -- fonts -------------------------------------------------------------------


class Font:
    """How one font turns codes into characters and widths, and back."""

    def __init__(self, entry: DictionaryObject, used: set[bytes] | None = None):
        self.entry = entry
        subtype = str(entry.get("/Subtype", ""))
        self.wide = subtype == "/Type0"
        base = str(entry.get("/BaseFont", "/Helvetica"))[1:]
        self.subset = bool(re.match(r"^[A-Z]{6}\+", base))
        self.name = re.sub(r"^[A-Z]{6}\+", "", base)
        inner = entry["/DescendantFonts"].get_object()[0].get_object() if self.wide else entry
        descriptor = inner.get("/FontDescriptor")
        self.descriptor = descriptor.get_object() if descriptor is not None else DictionaryObject()
        self.embedded = any(key in self.descriptor for key in ("/FontFile", "/FontFile2", "/FontFile3"))
        self.usable = subtype in ("/Type0", "/Type1", "/TrueType", "/MMType1") and (
            not self.wide or str(entry.get("/Encoding", "")) == "/Identity-H"
        )
        self.used = used if used is not None else set()

        self.text: dict[bytes, str] = {} if self.wide else self._simple_encoding()
        self.listed: dict[bytes, str] = {}
        mapping = entry.get("/ToUnicode")
        mapping = mapping.get_object() if mapping is not None else None
        if isinstance(mapping, StreamObject):
            self.listed = _read_cmap(mapping.get_data(), 2 if self.wide else 1)
            self.text.update(self.listed)

        self.widths: dict[bytes, float] = {}
        self.default = 0.0
        self._read_widths(inner)
        self._codes: dict[str, bytes] | None = None

    def _simple_encoding(self) -> dict[bytes, str]:
        encoding = self.entry.get("/Encoding")
        encoding = encoding.get_object() if encoding is not None else None
        base, differences = encoding, None
        if isinstance(encoding, DictionaryObject):
            base, differences = encoding.get("/BaseEncoding"), encoding.get("/Differences")
        if self.name in ("Symbol", "ZapfDingbats"):
            base = f"/{self.name}"
        table = charset_encoding.get(str(base)) or charset_encoding["/StandardCoding" if base is None else "/WinAnsiEncoding"]
        text = {bytes([code]): char for code, char in enumerate(table) if char and char != "\x00"}
        names = list(differences.get_object()) if differences is not None else []
        if base is None and "/FontFile" in self.descriptor:
            # A Type 1 program carries its own numbering, in readable form.
            own = re.findall(rb"dup\s+(\d+)\s*/(\S+)\s+put", self.descriptor["/FontFile"].get_object().get_data()[:60000])
            if own:
                text = {}
                names = [part for number, name in own for part in (int(number), NameObject("/" + name.decode("latin-1")))] + names
        code = 0
        for item in names:
            item = item.get_object() if hasattr(item, "get_object") else item
            if isinstance(item, NameObject):
                name = str(item)
                char = adobe_glyphs.get(name)
                if char is None and re.fullmatch(r"/uni[0-9A-Fa-f]{4}", name):
                    char = chr(int(name[4:], 16))
                text.pop(bytes([code & 255]), None)
                if char:
                    text[bytes([code & 255])] = char
                code += 1
            else:
                code = int(item)
        return text

    def _read_widths(self, inner: DictionaryObject) -> None:
        if self.wide:
            self.default = float(inner.get("/DW", 1000))
            items = [item.get_object() for item in (inner["/W"].get_object() if "/W" in inner else [])]
            at = 0
            while at < len(items) - 1:
                start = int(items[at])
                if isinstance(items[at + 1], ArrayObject):
                    for offset, width in enumerate(items[at + 1]):
                        self.widths[(start + offset).to_bytes(2, "big")] = float(width)
                    at += 2
                elif at + 2 < len(items):
                    for code in range(start, min(int(items[at + 1]), 65535) + 1):
                        self.widths[code.to_bytes(2, "big")] = float(items[at + 2])
                    at += 3
                else:
                    break
            return
        self.default = float(self.descriptor.get("/MissingWidth", 0))
        if "/Widths" in inner:
            first = int(inner.get("/FirstChar", 0))
            for offset, width in enumerate(inner["/Widths"].get_object()):
                if first + offset < 256:
                    self.widths[bytes([first + offset])] = float(width.get_object())
            return
        # One of the fourteen fonts every reader has, so the file omits widths.
        standard = _standard_name(self)
        for code, char in self.text.items():
            try:
                self.widths[code] = pdfmetrics.stringWidth(char, standard, 1000)
            except Exception:  # noqa: BLE001
                self.widths[code] = 500.0

    def split(self, data: bytes) -> list[bytes]:
        step = 2 if self.wide else 1
        return [data[i : i + step] for i in range(0, len(data) - step + 1, step)]

    def width(self, code: bytes) -> float:
        return self.widths.get(code, self.default)

    def code_for(self, char: str) -> bytes | None:
        """The code that draws this character, if the file really can draw it."""
        if self._codes is None:
            self._codes = {}
            for code, text in self.text.items():
                # A cut-down font often lists a full alphabet, with widths, while
                # holding only the letters in use. Any other would be invisible.
                if len(text) == 1 and (code in self.used or not (self.subset and self.embedded)):
                    if text not in self._codes or code in self.used:
                        self._codes[text] = code
        return self._codes.get(char)

    @property
    def style(self) -> tuple[str, bool, bool]:
        """(family, bold, italic), from the name first and the flags second."""
        name = self.name.lower().replace(" ", "")
        flags = int(self.descriptor.get("/Flags", 0))
        bold = any(word in name for word in ("bold", "black", "heavy", "semibd", "demi")) or bool(flags & (1 << 18))
        italic = any(word in name for word in ("italic", "oblique")) or float(self.descriptor.get("/ItalicAngle", 0)) != 0
        family = next((family for pattern, family in _FAMILIES if re.search(pattern, name)), None)
        if family is None:
            family = "LiberationMono" if flags & 1 else "LiberationSerif" if flags & 2 else "LiberationSans"
        return family, bold, italic


_FAMILIES = [
    (r"courier|liberationmono|consol|mono", "LiberationMono"),
    (r"dejavusans|verdana|tahoma", "DejaVuSans"),
    (r"dejavuserif", "DejaVuSerif"),
    (r"calibri|carlito", "Carlito"),
    (r"cambria|caladea", "Caladea"),
    (r"times|liberationserif|georgia|garamond|minion|roman|bookantiqua|palatino", "LiberationSerif"),
    (r"arial|helvetica|liberationsans|segoe|inter|roboto|opensans", "LiberationSans"),
]
_FONT_FOLDERS = [Path("/usr/share/fonts"), Path("/usr/local/share/fonts")]


def _read_cmap(data: bytes, width: int) -> dict[bytes, str]:
    found: dict[bytes, str] = {}

    def text(raw: bytes) -> str:
        return bytes.fromhex((raw + b"0" * (len(raw) % 2)).decode()).decode("utf-16-be", "ignore")

    def key(value: int) -> bytes:
        return value.to_bytes(width, "big")

    limit = 256**width
    for block in re.findall(rb"beginbfchar(.*?)endbfchar", data, re.S):
        for code, target in re.findall(rb"<([0-9a-fA-F]+)>\s*<([0-9a-fA-F]*)>", block):
            if int(code, 16) < limit:
                found[key(int(code, 16))] = text(target)
    for block in re.findall(rb"beginbfrange(.*?)endbfrange", data, re.S):
        for low, high, target in re.findall(
            rb"<([0-9a-fA-F]+)>\s*<([0-9a-fA-F]+)>\s*(<[0-9a-fA-F]*>|\[[^\]]*\])", block
        ):
            start, stop = int(low, 16), min(int(high, 16), limit - 1)
            if target.startswith(b"["):
                for offset, one in enumerate(re.findall(rb"<([0-9a-fA-F]*)>", target)):
                    if start + offset <= stop:
                        found[key(start + offset)] = text(one)
            else:
                base = text(target[1:-1])
                for offset in range(stop - start + 1 if base else 0):
                    found[key(start + offset)] = base[:-1] + chr(ord(base[-1]) + offset)
    return {code: value for code, value in found.items() if value and value != "\x00"}


def _standard_name(font: Font) -> str:
    if font.name in ("Symbol", "ZapfDingbats"):
        return font.name
    family, bold, italic = font.style
    if family == "LiberationSerif":
        return {(0, 0): "Times-Roman", (1, 0): "Times-Bold", (0, 1): "Times-Italic", (1, 1): "Times-BoldItalic"}[bold, italic]
    base = "Courier" if family == "LiberationMono" else "Helvetica"
    ending = ("Bold" if bold else "") + ("Oblique" if italic else "")
    return f"{base}-{ending}" if ending else base


def _family_file(family: str, bold: bool, italic: bool) -> Path | None:
    endings = {
        (False, False): ["-Regular", ""],
        (True, False): ["-Bold"],
        (False, True): ["-Italic", "-Oblique"],
        (True, True): ["-BoldItalic", "-BoldOblique"],
    }[bold, italic]
    for folder in _FONT_FOLDERS:
        for ending in endings:
            for path in folder.rglob(f"{family}{ending}.ttf") if folder.is_dir() else []:
                return path
    return None


def _spare_font(font: Font, characters: str) -> Font:
    """A small font holding just these characters, matching this font's look."""
    family, bold, italic = font.style
    # DejaVu often ships without its slanted faces; a true italic of a close
    # family is better than an upright one.
    choices = [(family, bold, italic), ("LiberationSans", bold, italic), ("DejaVuSans", bold, italic), ("DejaVuSans", bold, False)]
    for choice in choices:
        path = _family_file(*choice)
        if path is None:
            continue
        label = f"spare-{path.stem}"
        if label not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont(label, str(path)))
        glyphs = pdfmetrics.getFont(label).face.charToGlyph
        if all(ord(char) in glyphs for char in characters):
            break
    else:
        label = _standard_name(font)
        for char in characters:
            if char not in charset_encoding["/WinAnsiEncoding"]:
                raise ValidationError(f'The letter "{char}" is not available in a matching font')
    packet = io.BytesIO()
    pdf = canvas.Canvas(packet)
    pdf.setFont(label, 10)
    pdf.drawString(0, 0, characters)
    pdf.save()
    page = PdfReader(packet).pages[0]
    # The page also lists reportlab's default font; ours is the one that has
    # the characters as proven, or the named standard one.
    fonts = [Font(entry.get_object()) for entry in page["/Resources"]["/Font"].values()]
    for candidate in fonts:
        candidate.used = set(candidate.listed)  # made just now, for these letters
    for candidate in fonts:
        if all(candidate.code_for(char) for char in characters) and (
            candidate.embedded or candidate.name == label
        ):
            return candidate
    raise ValidationError("Those letters could not be added in a matching font")


# -- finding the text --------------------------------------------------------


@dataclass
class Glyph:
    op: int
    item: int  # which string of a TJ array
    place: int  # which code within that string
    code: bytes
    text: str
    matrix: Matrix  # text matrix as this glyph starts
    advance: float  # along the baseline, in text space


@dataclass
class Look:
    """Everything that has to match for two glyphs to be one piece of text."""

    font: bytes
    size: float
    char_space: float
    word_space: float
    stretch: float
    rise: float
    mode: int
    color: bytes
    ctm: Matrix
    clip: tuple[float, float, float, float] | None  # what the drawing is fenced in to


@dataclass
class Segment:
    index: int
    look: Look
    font: Font
    glyphs: list[Glyph] = field(default_factory=list)
    offsets: list[float] = field(default_factory=list)
    hidden: bool = False  # invisible, or painted over by a picture

    @property
    def end(self) -> float:
        return self.offsets[-1] + self.glyphs[-1].advance

    @property
    def units(self) -> list[tuple[str, int | None]]:
        """The text as (characters, glyph), with gaps that read as spaces."""
        units: list[tuple[str, int | None]] = []
        reached = None
        for number, glyph in enumerate(self.glyphs):
            gap = 0 if reached is None else self.offsets[number] - reached
            if gap > 0.18 * self.look.size * self.look.stretch and not (units and units[-1][0].isspace()) and not glyph.text.isspace():
                units.append((" ", None))
            units.append((glyph.text, number))
            reached = self.offsets[number] + glyph.advance
        return units

    @property
    def text(self) -> str:
        return "".join(text for text, _ in self.units)


@dataclass
class Layer:
    """One content stream: the page's own, or a form drawn on it."""

    data: bytes
    ops: list[Op]
    resources: DictionaryObject
    blocks: dict[int, int]  # each operator's text block -> its ET
    marks: dict[int, list[int]]  # operators inside marked content that spells itself out
    segments: list[Segment]
    base: Matrix = IDENTITY  # the space the stream starts in
    form: bytes | None = None
    draw_op: Op | None = None


def _content(owner) -> bytes:
    if isinstance(owner, StreamObject):
        return owner.get_data()
    content = owner.get("/Contents")
    content = content.get_object() if content is not None else None
    if content is None:
        return b""
    if isinstance(content, ArrayObject):
        return b"\n".join(part.get_object().get_data() for part in content)
    return content.get_data()


def _resources(owner) -> DictionaryObject:
    found = owner.get("/Resources")
    return found.get_object() if found is not None else DictionaryObject()


class _Fonts:
    """Fonts by object, with the codes the document really uses in each."""

    def __init__(self, document):
        self.used: dict[int, set[bytes]] = {}
        self.known: dict[object, Font] = {}
        for page in list(document.pages)[:SCAN_PAGES]:
            try:
                self._scan(page, 0)
            except Exception:  # noqa: BLE001 -- only makes us borrow a font sooner
                logger.info("Skipped a page while collecting letters", exc_info=True)

    @staticmethod
    def _key(resources: DictionaryObject, name: bytes):
        fonts = resources.get("/Font")
        fonts = fonts.get_object() if fonts is not None else {}
        label = "/" + name.decode("latin-1")
        if label not in fonts:
            return None, None
        raw = fonts.raw_get(label)
        return getattr(raw, "idnum", id(raw.get_object())), raw.get_object()

    def _scan(self, owner, depth: int) -> None:
        resources = _resources(owner)
        current, wide = None, False
        for op in read_ops(_content(owner)):
            if op.name == b"Tf" and len(op.args) > 1:
                current, entry = self._key(resources, op.args[0])
                wide = entry is not None and entry.get("/Subtype") == "/Type0"
            elif op.name in (b"Tj", b"TJ", b"'", b'"') and op.args and current is not None:
                strings = op.args[-1] if isinstance(op.args[-1], list) else [op.args[-1]]
                step = 2 if wide else 1
                for text in strings:
                    if isinstance(text, bytes):
                        self.used.setdefault(current, set()).update(text[i : i + step] for i in range(0, len(text), step))
            elif op.name == b"Do" and op.args and depth < 2:
                form = _form(resources, op.args[0])
                if form is not None:
                    self._scan(form, depth + 1)

    def get(self, resources: DictionaryObject, name: bytes) -> Font | None:
        key, entry = self._key(resources, name)
        if entry is None:
            return None
        if key not in self.known:
            self.known[key] = Font(entry, self.used.get(key, set()))
        return self.known[key]


def _form(resources: DictionaryObject, name: bytes):
    objects = resources.get("/XObject")
    label = "/" + name.decode("latin-1")
    if objects is None or label not in objects.get_object():
        return None
    form = objects.get_object()[label].get_object()
    return form if form.get("/Subtype") == "/Form" else None


def _number(args: list, at: int = 0) -> float:
    return args[at] if at < len(args) and isinstance(args[at], float) else 0.0


def _read_layers(page, fonts: _Fonts) -> list[Layer]:
    """The page's stream, then each form it draws directly."""
    layers = [_read_layer(_content(page), _resources(page), IDENTITY, fonts)]
    main = layers[0][0]
    for op, ctm in layers[0][1]:
        form = _form(main.resources, op.args[0])
        if form is None:
            continue
        inner = _resources(form) if "/Resources" in form else main.resources
        matrix = tuple(float(v) for v in form.get("/Matrix", IDENTITY))
        layer, _ = _read_layer(form.get_data(), inner, _mul(matrix, ctm), fonts)
        layer.form, layer.draw_op = bytes(op.args[0]), op
        layer.base = _mul(matrix, ctm)
        layers.append((layer, []))
    result = [layer for layer, _ in layers]
    number = 0
    for layer in result:
        for segment in layer.segments:
            segment.index, number = number, number + 1
    return result


def _read_layer(data: bytes, resources: DictionaryObject, ctm: Matrix, fonts: _Fonts):
    ops = read_ops(data)
    start = {"ctm": ctm, "font": None, "size": 0.0, "tc": 0.0, "tw": 0.0, "tz": 1.0, "ts": 0.0, "tr": 0, "tl": 0.0, "space": b"", "color": b"", "clip": None}
    state, stack = dict(start), []
    tm = tlm = IDENTITY
    blocks: dict[int, int] = {}
    marks: dict[int, list[int]] = {}
    open_marks: list[int | None] = []
    segments: list[Segment] = []
    drawn: list[tuple[Op, Matrix]] = []
    pictures: list[tuple[int, Matrix]] = []
    path: list[tuple[float, float]] = []
    fencing = False
    block: list[int] = []

    def show(number: int, op: Op) -> None:
        nonlocal tm
        font = fonts.get(resources, state["font"]) if state["font"] is not None else None
        content = op.args[-1] if op.args else b""
        for item, piece in enumerate(content if isinstance(content, list) else [content]):
            if isinstance(piece, float):
                tm = _mul((1, 0, 0, 1, -piece / 1000 * state["size"] * state["tz"], 0), tm)
                continue
            if not isinstance(piece, bytes) or font is None:
                continue
            for place, code in enumerate(font.split(piece)):
                spacing = state["tc"] + (state["tw"] if code == b" " else 0)
                advance = (font.width(code) / 1000 * state["size"] + spacing) * state["tz"]
                # A letter the file does not name still has to move with its line.
                text = font.text.get(code, "\ufffd")
                look = Look(state["font"], state["size"], state["tc"], state["tw"], state["tz"], state["ts"], state["tr"], state["color"], state["ctm"], state["clip"])
                glyph = Glyph(number, item, place, code, text, tm, advance)
                # Fonts we cannot read are left out: no change could be made.
                if font.usable and state["size"]:
                    _join(segments, glyph, look, font)
                tm = _mul((1, 0, 0, 1, advance, 0), tm)

    def next_line(x: float, y: float) -> None:
        nonlocal tm, tlm
        tm = tlm = _mul((1, 0, 0, 1, x, y), tlm)

    for number, op in enumerate(ops):
        name, args = op.name, op.args
        if name == b"q":
            stack.append(dict(state))
        elif name == b"Q":
            state = stack.pop() if stack else state
        elif name == b"cm" and len(args) == 6:
            state["ctm"] = _mul(tuple(_number(args, i) for i in range(6)), state["ctm"])
        elif name in (b"g", b"rg", b"k"):
            state["space"], state["color"] = b"", data[op.start : op.end]
        elif name == b"cs":
            state["space"] = state["color"] = data[op.start : op.end]
        elif name in (b"sc", b"scn"):
            state["color"] = state["space"] + b" " + data[op.start : op.end]
        elif name == b"BT":
            tm = tlm = IDENTITY
            block = []
        elif name == b"ET":
            blocks.update({member: number for member in block})
            block = []
        elif name == b"Tf" and len(args) > 1:
            state["font"], state["size"] = bytes(args[0]), _number(args, 1)
        elif name in (b"Tc", b"Tw", b"TL", b"Ts"):
            state[name.decode().lower()] = _number(args)
        elif name == b"Tz":
            state["tz"] = _number(args) / 100 or 1.0
        elif name == b"Tr":
            state["tr"] = int(_number(args))
        elif name == b"Td":
            next_line(_number(args, 0), _number(args, 1))
        elif name == b"TD":
            state["tl"] = -_number(args, 1)
            next_line(_number(args, 0), _number(args, 1))
        elif name == b"Tm" and len(args) == 6:
            tm = tlm = tuple(_number(args, i) for i in range(6))
        elif name == b"T*":
            next_line(0, -state["tl"])
        elif name in (b"Tj", b"TJ"):
            show(number, op)
        elif name in (b"'", b'"'):
            if name == b'"' and len(args) > 2:
                state["tw"], state["tc"] = _number(args, 0), _number(args, 1)
            next_line(0, -state["tl"])
            show(number, op)
        elif name == b"re" and len(args) == 4:
            x, y, w, h = (_number(args, i) for i in range(4))
            path += [_mul((1, 0, 0, 1, px, py), state["ctm"])[4:] for px in (x, x + w) for py in (y, y + h)]
        elif name in (b"m", b"l", b"c", b"v", b"y"):
            path += [_mul((1, 0, 0, 1, args[i], args[i + 1]), state["ctm"])[4:] for i in range(0, len(args) - 1, 2)]
        elif name in (b"W", b"W*"):
            fencing = True
        elif name in (b"n", b"f", b"F", b"f*", b"S", b"s", b"B", b"B*", b"b", b"b*"):
            if fencing and path:
                xs, ys = [p[0] for p in path], [p[1] for p in path]
                fence, old = (min(xs), min(ys), max(xs), max(ys)), state["clip"]
                state["clip"] = fence if old is None else (*map(max, fence[:2], old[:2]), *map(min, fence[2:], old[2:]))
            path, fencing = [], False
        elif name == b"Do" and args:
            drawn.append((op, state["ctm"]))
            if _is_solid_picture(resources, args[0]):
                pictures.append((number, state["ctm"]))
        elif name in (b"BMC", b"BDC"):
            spelled = name == b"BDC" and isinstance(args[-1], dict) and b"/ActualText" in args[-1]["raw"]
            open_marks.append(number if spelled else None)
        elif name == b"EMC" and open_marks:
            open_marks.pop()
        block.append(number)
        inside = [mark for mark in open_marks if mark is not None]
        if inside:
            marks[number] = inside
    for segment in segments:
        segment.hidden = segment.look.mode in (3, 7) or any(
            number > segment.glyphs[-1].op and _covers(place, segment) for number, place in pictures
        )
    return Layer(data, ops, resources, blocks, marks, segments), drawn


def _is_solid_picture(resources: DictionaryObject, name: bytes) -> bool:
    objects = resources.get("/XObject")
    found = objects.get_object().get("/" + name.decode("latin-1")) if objects is not None else None
    found = found.get_object() if found is not None else {}
    see_through = any(key in found for key in ("/SMask", "/Mask", "/ImageMask"))
    return found.get("/Subtype") == "/Image" and not see_through


def _inverse(m: Matrix) -> Matrix:
    det = m[0] * m[3] - m[1] * m[2] or 1.0
    a, b, c, d = m[3] / det, -m[1] / det, -m[2] / det, m[0] / det
    return (a, b, c, d, -(m[4] * a + m[5] * c), -(m[4] * b + m[5] * d))


def _covers(place: Matrix, segment: Segment) -> bool:
    """Whether a picture, drawn as the unit square, lies over all of a line."""
    back = _mul(_user_matrix(segment), _inverse(place))
    corners = [_mul((1, 0, 0, 1, x, y), back)[4:] for x in (0, segment.end) for y in (0, 0.5 * segment.look.size)]
    return all(-0.001 <= value <= 1.001 for corner in corners for value in corner)


def _along(origin: Matrix, matrix: Matrix) -> tuple[float, float]:
    """How far one glyph start lies from another: along the baseline, and off it."""
    a, b = origin[0], origin[1]
    dx, dy = matrix[4] - origin[4], matrix[5] - origin[5]
    length = a * a + b * b or 1.0
    return (dx * a + dy * b) / length, (dy * a - dx * b) / length


def _join(segments: list[Segment], glyph: Glyph, look: Look, font: Font) -> None:
    if segments:
        last = segments[-1]
        origin = last.glyphs[0].matrix
        same = last.look == look and all(math.isclose(a, b, abs_tol=1e-4) for a, b in zip(origin[:4], glyph.matrix[:4], strict=True))
        if same:
            along, off = _along(origin, glyph.matrix)
            gap = along - last.end
            if abs(off) < 0.05 * look.size and -0.35 * look.size < gap < 0.9 * look.size:
                last.glyphs.append(glyph)
                last.offsets.append(along)
                return
    segments.append(Segment(-1, look, font, [glyph], [0.0]))


# -- what the editor shows ---------------------------------------------------


def _user_matrix(segment: Segment) -> Matrix:
    return _mul(segment.glyphs[0].matrix, segment.look.ctm)


def _css_color(color: bytes) -> str:
    """The fill colour for the screen; black when it is not a plain one."""
    found = re.search(rb"((?:-?[\d.]+\s+){1,4})(g|rg|k|sc|scn)\s*$", color)
    if not found:
        return "#000000"
    values = [min(max(float(v), 0), 1) for v in found.group(1).split()]
    if len(values) == 1:
        values *= 3
    elif len(values) == 4:
        values = [(1 - v) * (1 - values[3]) for v in values[:3]]
    return "#" + "".join(f"{round(v * 255):02x}" for v in values[:3]) if len(values) == 3 else "#000000"


def list_text(source: Source, number: int) -> list[dict]:
    """The changeable pieces of text on one page, placed as displayed."""
    if not 1 <= number <= source.page_count:
        raise ValidationError(f"Page {number} does not exist")
    page = source.reader.pages[number - 1]
    width, height = _shown_size(page)
    found = []
    for layer in _read_layers(page, _Fonts(source.reader)):
        for segment in layer.segments:
            text = segment.text
            if segment.hidden or not text.replace("\ufffd", "").strip():
                continue
            matrix, size = _user_matrix(segment), segment.look.size
            up = float(segment.font.descriptor.get("/Ascent", 0) or 0) / 1000
            up = up if 0.5 < up < 1.3 else 0.9
            corners = [
                _to_shown(page, *_mul((1, 0, 0, 1, x, y), matrix)[4:])
                for x in (0, segment.end)
                for y in (-0.22 * size, up * size)
            ]
            xs, ys = [p[0] for p in corners], [p[1] for p in corners]
            if max(xs) <= 0 or max(ys) <= 0 or min(xs) >= width or min(ys) >= height:
                continue  # off the page
            base = _to_shown(page, *_mul((1, 0, 0, 1, 0, 0), matrix)[4:])
            ahead = _to_shown(page, *_mul((1, 0, 0, 1, 1, 0), matrix)[4:])
            family, bold, italic = segment.font.style
            found.append(
                {
                    "index": segment.index,
                    "text": text,
                    "x": min(xs),
                    "y": height - max(ys),
                    "w": max(xs) - min(xs),
                    "h": max(ys) - min(ys),
                    "baseline": height - base[1],
                    "size": abs(size) * math.hypot(matrix[2], matrix[3]),
                    "angle": round(math.degrees(math.atan2(ahead[1] - base[1], ahead[0] - base[0]))),
                    "family": "mono" if "Mono" in family else "serif" if family in ("LiberationSerif", "DejaVuSerif", "Caladea") else "sans",
                    "color": _css_color(segment.look.color),
                    "bold": bold,
                    "italic": italic,
                }
            )
    return found


# -- making the change -------------------------------------------------------


@dataclass
class Change:
    page: int
    index: int
    old: str
    new: str


@dataclass
class Piece:
    font: Font | None  # None for a plain gap
    code: bytes
    at: float
    width: float


def _tidy(text: str) -> str:
    text = unicodedata.normalize("NFC", re.sub(r"[\r\n\t]+", " ", text)).replace("\u00a0", " ")
    return "".join(char for char in text if char == " " or not unicodedata.category(char).startswith("C"))


def _plan(segment: Segment, new: str, spare: dict[tuple, Font]):
    """Compare old and new, and lay out what follows the first difference.

    Returns (first glyph to lift out, pieces to draw, how far the end moved).
    """
    units = segment.units
    size, stretch = segment.look.size, segment.look.stretch
    head = at = 0
    while head < len(units) and new.startswith(units[head][0], at):
        at += len(units[head][0])
        head += 1
    tail, stop = 0, len(new)
    while tail < len(units) - head and stop - len(units[-1 - tail][0]) >= at and new.endswith(units[-1 - tail][0], 0, stop):
        stop -= len(units[-1 - tail][0])
        tail += 1
    middle = new[at:stop]
    glyphs, offsets = segment.glyphs, segment.offsets

    def begins(unit: int) -> float:
        """Where a unit starts; a gap starts where the letter before it ends."""
        if unit >= len(units):
            return segment.end
        number = units[unit][1]
        if number is not None:
            return offsets[number]
        before = units[unit - 1][1]
        return offsets[before] + glyphs[before].advance

    spaces = [begins(i + 1) - begins(i) for i, (text, _) in enumerate(units[:-1]) if text.isspace()]
    own_space = segment.font.code_for(" ")
    if spaces:
        space = sorted(spaces)[len(spaces) // 2]
    else:
        space = ((segment.font.width(own_space) if own_space else 260) / 1000 * size + segment.look.char_space) * stretch

    missing = {char for char in middle if char != " " and segment.font.code_for(char) is None}
    other = None
    if missing:
        letters = "".join(sorted(missing))
        key = (segment.font.style, letters)
        if key not in spare:
            spare[key] = _spare_font(segment.font, letters)
        other = spare[key]

    pen = begins(head)
    pieces: list[Piece] = []
    for char in middle:
        if char == " ":
            pieces.append(Piece(segment.font if own_space else None, own_space or b"", pen, space))
            pen += space
            continue
        font = segment.font if char not in missing else other
        code = font.code_for(char)
        width = font.width(code) / 1000 * size * stretch
        pieces.append(Piece(font, code, pen, width))
        pen += width + segment.look.char_space * stretch
    moved = pen - begins(len(units) - tail)
    for text, number in units[len(units) - tail :]:
        if number is not None:
            glyph = glyphs[number]
            width = segment.font.width(glyph.code) / 1000 * size * stretch
            pieces.append(Piece(segment.font, glyph.code, offsets[number] + moved, width))
    lifted = next((number for _, number in units[head:] if number is not None), len(glyphs))
    return lifted, pieces, moved


def _literal(code: bytes) -> bytes:
    return b"<" + code.hex().upper().encode() + b">"


def _f(value: float) -> bytes:
    text = f"{value:.6f}".rstrip("0").rstrip(".")
    return (text if text not in ("", "-0") else "0").encode()


def _draw(segment: Segment, pieces: list[Piece], name_of, shift: tuple[float, float]) -> bytes:
    """Instructions for the pieces, in the look of the line they belong to."""
    look = segment.look
    a, b, c, d, e, f = segment.glyphs[0].matrix
    out = [b"\nq", look.color] if look.color else [b"\nq"]
    out.append(b"BT 0 Tc 0 Tw " + _f(look.stretch * 100) + b" Tz " + _f(look.rise) + b" Ts %d Tr" % look.mode)
    at = 0
    drawable = [piece for piece in pieces if piece.font is not None]
    while at < len(drawable):
        font = drawable[at].font
        run = [drawable[at]]
        while at + len(run) < len(drawable) and drawable[at + len(run)].font is font:
            run.append(drawable[at + len(run)])
        at += len(run)
        start = run[0].at
        out.append(b"/" + name_of(font) + b" " + _f(look.size) + b" Tf")
        place = (a, b, c, d, e + start * a + shift[0], f + start * b + shift[1])
        out.append(b" ".join(_f(value) for value in place) + b" Tm")
        shown = b"["
        for piece, following in zip(run, [*run[1:], None], strict=True):
            shown += _literal(piece.code)
            if following is not None:
                extra = (piece.at + piece.width - following.at) * 1000 / (look.size * look.stretch)
                if abs(extra) > 0.05:
                    shown += _f(extra)
        out.append(shown + b"] TJ")
    out.append(b"ET\nQ\n")
    return b"\n".join(out)


def _without(op: Op, gone: set[tuple[int, int]], glyphs: dict[tuple[int, int], Glyph], segment: Segment) -> bytes:
    """A show operator with some letters taken out.

    Each one leaves behind exactly the space it took, so nothing that is drawn
    afterwards moves.
    """
    look, font = segment.look, segment.font
    content = op.args[-1]
    parts: list[bytes] = []
    for item, piece in enumerate(content if isinstance(content, list) else [content]):
        if isinstance(piece, float):
            parts.append(_f(piece))
            continue
        if not isinstance(piece, bytes):
            continue
        keep = b""
        for place, code in enumerate(font.split(piece)):
            if (item, place) not in gone:
                keep += code
                continue
            if keep:
                parts.append(_literal(keep))
                keep = b""
            parts.append(_f(-glyphs[item, place].advance * 1000 / (look.size * look.stretch)))
        if keep:
            parts.append(_literal(keep))
    lead = b""
    if op.name == b"'":
        lead = b"T* "
    elif op.name == b'"':
        lead = _f(_number(op.args, 0)) + b" Tw " + _f(_number(op.args, 1)) + b" Tc T* "
    return lead + b"[" + b" ".join(parts) + b"] TJ"


def _edit_layer(
    writer: PdfWriter, layer: Layer, wanted: dict[int, str], unwanted=lambda segment, number: False
) -> tuple[bytes, DictionaryObject, float]:
    """The layer's new instructions and resources, and its furthest right edge.

    `unwanted` picks letters of hidden text to take out.
    """
    spare: dict[tuple, Font] = {}
    added: dict[int, bytes] = {}
    resources = layer.resources
    table = resources.get("/Font")
    names = DictionaryObject(table.get_object()) if table is not None else DictionaryObject()

    def name_for(segment: Segment):
        def name_of(font: Font) -> bytes:
            if font is segment.font:
                return re.sub(rb"[^\w.+-]", lambda m: b"#%02X" % m.group()[0], segment.look.font)
            if id(font) not in added:
                number = 1
                while f"/Added{number}" in names:
                    number += 1
                names[NameObject(f"/Added{number}")] = writer._add_object(font.entry.clone(writer))
                added[id(font)] = b"Added%d" % number
            return added[id(font)]

        return name_of

    removed: dict[int, dict[tuple[int, int], tuple[Glyph, Segment]]] = {}
    inserted: dict[int, bytes] = {}
    last = b""
    edge = 0.0

    def lift(segment: Segment, first: int) -> None:
        for glyph in segment.glyphs[first:]:
            removed.setdefault(glyph.op, {})[glyph.item, glyph.place] = (glyph, segment)

    def put(segment: Segment, pieces: list[Piece], shift, free: bool) -> None:
        nonlocal edge, last
        drawing = _draw(segment, pieces, name_for(segment), shift)
        if free:
            place = _mul(segment.look.ctm, _inverse(layer.base))
            last += b"\nq " + b" ".join(_f(value) for value in place) + b" cm" + drawing + b"Q\n"
        else:
            end = layer.blocks.get(segment.glyphs[-1].op, len(layer.ops) - 1)
            inserted[end] = inserted.get(end, b"") + drawing
        if pieces:
            reach = pieces[-1].at + pieces[-1].width
            edge = max(edge, _mul((1, 0, 0, 1, reach, 0), _user_matrix(segment))[4])

    pushed: dict[int, list[float]] = {}
    for segment in layer.segments:
        if segment.hidden:
            for number, glyph in enumerate(segment.glyphs):
                if unwanted(segment, number):
                    removed.setdefault(glyph.op, {})[glyph.item, glyph.place] = (glyph, segment)
            continue
        push = pushed.get(segment.index)
        if segment.index not in wanted and push is None:
            continue
        first, pieces, moved = 0, [], 0.0
        if segment.index in wanted:
            first, pieces, moved = _plan(segment, wanted[segment.index], spare)
        # Table cells and columns are often fenced in to the old text's width.
        # A line that no longer fits is drawn after everything else, where it is
        # not cut off, and whole, so that it still reads and copies as one.
        px, py = push or (0.0, 0.0)
        free = bool(pieces or push) and _cut_off(segment, pieces, px, py)
        if push is not None or free:
            # Carried along whole, so its unchanged beginning moves as well.
            whole = [
                Piece(segment.font, g.code, o, segment.font.width(g.code) / 1000 * segment.look.size * segment.look.stretch)
                for g, o in zip(segment.glyphs[:first] if segment.index in wanted else segment.glyphs, segment.offsets, strict=False)
            ]
            pieces, first = whole + pieces, 0
        # From page space back into the space this segment's matrix lives in.
        ca, cb, cc, cd, _, _ = segment.look.ctm
        det = ca * cd - cb * cc or 1.0
        lift(segment, first)
        put(segment, pieces, ((px * cd - py * cc) / det, (py * ca - px * cb) / det), free)
        if abs(moved) > 0.01 or push:
            a, b = _user_matrix(segment)[:2]
            step = [px + moved * a, py + moved * b]
            follower = _follower(layer.segments, segment)
            if follower is not None:
                pushed[follower.index] = step

    pieces_out: list[bytes] = []
    marks = {mark for number in removed for mark in layer.marks.get(number, [])}
    at = 0
    for number, op in enumerate(layer.ops):
        if number in removed:
            gone = removed[number]
            segment = next(iter(gone.values()))[1]
            pieces_out += [layer.data[at : op.start], _without(op, set(gone), {k: v[0] for k, v in gone.items()}, segment)]
            at = op.end
        elif number in marks:
            # Hidden text spelling out letters that are no longer there.
            pieces_out += [layer.data[at : op.start], b"/" + bytes(op.args[0]) + b" <<>> BDC"]
            at = op.end
        if number in inserted:
            pieces_out += [layer.data[at : op.end], inserted[number]]
            at = op.end
    pieces_out.append(layer.data[at:])
    if last:
        # Back to the state the stream began in, even if it is left unbalanced.
        depth = lowest = 0
        for op in layer.ops:
            depth += {b"q": 1, b"Q": -1}.get(op.name, 0)
            lowest = min(lowest, depth)
        pieces_out = [b"q\n" * (1 - lowest), *pieces_out, b"\nQ" * (1 - lowest + depth), last]
    if added:
        resources = DictionaryObject(resources)
        resources[NameObject("/Font")] = names
    return b"".join(pieces_out), resources, edge


def _cut_off(segment: Segment, pieces: list[Piece], px: float, py: float) -> bool:
    if segment.look.clip is None:
        return False
    reach = pieces[-1].at + pieces[-1].width if pieces else segment.end
    x, y = _mul((1, 0, 0, 1, reach, 0), _user_matrix(segment))[4:]
    left, bottom, right, top = segment.look.clip
    return not (left - 0.5 <= x + px <= right + 0.5 and bottom - 0.5 <= y + py <= top + 0.5)


def _follower(segments: list[Segment], segment: Segment) -> Segment | None:
    """The piece that carries straight on from this one, such as a bold word."""
    origin = _user_matrix(segment)
    size = segment.look.size
    best, nearest = None, None
    for other in segments:
        if other.index <= segment.index or other.hidden:
            continue
        matrix = _user_matrix(other)
        if abs(matrix[1] * origin[0] - matrix[0] * origin[1]) > 1e-3 * abs(origin[0] * matrix[0] + origin[1] * matrix[1] or 1):
            continue
        along, off = _along(origin, matrix)
        gap = along - segment.end
        if abs(off) < 0.1 * size and -0.3 * size < gap < 0.9 * size and (nearest is None or gap < nearest):
            best, nearest = other, gap
    return best


Area = tuple[float, float, float, float]


def change_text(writer: PdfWriter, changes: list[Change], erase: dict[int, list[Area]] | None = None) -> str | None:
    """Apply the changes to an open document. Returns a note for the user.

    `erase` lists areas per page, as displayed (left, top, right, bottom),
    whose hidden text goes: the words recognised behind a changed scan.
    """
    fonts = _Fonts(writer)
    erase = erase or {}
    by_page: dict[int, dict[int, Change]] = {}
    for change in changes:
        if not 1 <= change.page <= len(writer.pages):
            raise ValidationError(f"Page {change.page} does not exist")
        by_page.setdefault(change.page, {})[change.index] = change
    for number in erase:
        by_page.setdefault(number, {})
    over = []
    for number, group in by_page.items():
        page = writer.pages[number - 1]
        layers = _read_layers(page, fonts)
        known = {segment.index: segment for layer in layers for segment in layer.segments if not segment.hidden}
        unwanted = _inside(page, erase.get(number, []))
        wanted: dict[int, str] = {}
        for index, change in group.items():
            # Guards against changing the wrong line if the file is not the
            # one the text was read from.
            if index not in known or known[index].text != change.old:
                raise ValidationError("The text to change was not found. Open the file again.")
            new = _tidy(change.new)
            if new != change.old:
                wanted[index] = new
        main, forms = layers[0], layers[1:]
        extra: list[tuple[Op, bytes]] = []
        objects = main.resources.get("/XObject")
        objects = DictionaryObject(objects.get_object()) if objects is not None else DictionaryObject()
        edge = 0.0
        for form in forms:
            mine = {s.index: wanted[s.index] for s in form.segments if s.index in wanted}
            if not mine and not _has_unwanted(form, unwanted):
                continue
            # A form can be drawn in several places. The changed one becomes a
            # copy of its own, so the others stay as they are.
            data, resources, reach = _edit_layer(writer, form, mine, unwanted)
            edge = max(edge, reach)
            original = objects["/" + form.form.decode("latin-1")].get_object()
            copy = DecodedStreamObject()
            copy.set_data(data)
            for key in original:
                if key not in ("/Filter", "/DecodeParms", "/Length", "/Resources"):
                    copy[NameObject(key)] = original.raw_get(key)
            copy[NameObject("/Resources")] = resources
            label = f"Changed{len(extra) + 1}"
            while f"/{label}" in objects:
                label += "x"
            objects[NameObject(f"/{label}")] = writer._add_object(copy.flate_encode())
            extra.append((form.draw_op, b"/" + label.encode() + b" Do"))

        mine = {s.index: wanted[s.index] for s in main.segments if s.index in wanted}
        touch = bool(mine) or _has_unwanted(main, unwanted)
        if not touch and not extra:
            continue
        # Swap the drawing calls first, from the end, so positions stay true.
        if extra:
            data = main.data
            for op, call in sorted(extra, key=lambda pair: -pair[0].start):
                data = data[: op.start] + call + data[op.end :]
            resources = DictionaryObject(main.resources)
            resources[NameObject("/XObject")] = objects
            page[NameObject("/Resources")] = resources
            _write_content(writer, page, data)
            main = _read_layers(page, fonts)[0]
        if touch:
            data, resources, reach = _edit_layer(writer, main, mine, unwanted)
            edge = max(edge, reach)
            page[NameObject("/Resources")] = resources
            _write_content(writer, page, data)
        if edge > float(page.cropbox.right) - 4 and not page.rotation:
            over.append(number)
    if over:
        return f"A changed line on page {', '.join(map(str, over))} now runs off the right edge. Shorten it or split it."
    return None


def _inside(page, areas: list[Area]):
    _, height = _shown_size(page)

    def unwanted(segment: Segment, number: int) -> bool:
        middle = segment.offsets[number] + segment.glyphs[number].advance / 2
        point = _mul((1, 0, 0, 1, middle, 0.25 * segment.look.size), _user_matrix(segment))[4:]
        x, y = _to_shown(page, *point)
        return any(left <= x <= right and top <= height - y <= bottom for left, top, right, bottom in areas)

    return unwanted


def _has_unwanted(layer: Layer, unwanted) -> bool:
    return any(s.hidden and any(unwanted(s, n) for n in range(len(s.glyphs))) for s in layer.segments)


def _write_content(writer: PdfWriter, page, data: bytes) -> None:
    content = DecodedStreamObject()
    content.set_data(data)
    page[NameObject("/Contents")] = writer._add_object(content.flate_encode())

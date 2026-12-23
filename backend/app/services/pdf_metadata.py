"""Document metadata: keep what the author wrote, record honestly what we did.

A PDF carries its properties twice -- the /Info dictionary and an XMP packet --
and readers disagree about which one to show. Every write goes through here so
the two always say the same thing, and so that:

* the original title, author, creator and creation date survive processing;
* the modification date and producer say when, and by what, the file was last
  written. They are never carried over from the original, because that would
  present a changed document as an untouched one.
"""
from __future__ import annotations

import logging
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

from pypdf import PdfWriter
from pypdf.generic import DictionaryObject, NameObject, StreamObject

logger = logging.getLogger(__name__)

# A zero byte separates words in a PDF, like a space. pypdf reads it as part of
# the name before it, which made pictures vanish from files written that way.
# Here because every path that saves a document goes through this module.
NameObject.delimiter_pattern = re.compile(rb"[\s\x00]+|[\(\)<>\[\]{}/%]")
_read_name = NameObject.read_from_stream


def _read_name_and_zeros(stream, pdf):
    name = _read_name(stream, pdf)
    follow = stream.read(1)
    while follow == b"\x00":
        follow = stream.read(1)
    if follow:
        stream.seek(-1, 1)
    return name


NameObject.read_from_stream = staticmethod(_read_name_and_zeros)

PRODUCER = "Contract Signing App"
EDITABLE = ("title", "author", "subject", "keywords")

RDF = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
DC = "http://purl.org/dc/elements/1.1/"
XMP = "http://ns.adobe.com/xap/1.0/"
PDF = "http://ns.adobe.com/pdf/1.3/"
XML = "http://www.w3.org/XML/1998/namespace"
for _prefix, _uri in {
    "rdf": RDF,
    "dc": DC,
    "xmp": XMP,
    "pdf": PDF,
    "x": "adobe:ns:meta/",
    "xmpMM": "http://ns.adobe.com/xap/1.0/mm/",
    "pdfaid": "http://www.aiim.org/pdfa/ns/id/",
}.items():
    ET.register_namespace(_prefix, _uri)

_PDF_DATE = re.compile(
    r"^D?:?(\d{4})(\d{2})?(\d{2})?(\d{2})?(\d{2})?(\d{2})?\s*(?:([Zz+\-])(?:(\d{2})'?(\d{2})?'?)?)?"
)


def pdf_date(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("D:%Y%m%d%H%M%SZ")


def pdf_date_to_iso(value: str | None) -> str | None:
    """PDF date to ISO 8601, or None when it is not a real date."""
    match = _PDF_DATE.match((value or "").strip())
    if not match:
        return None
    year, month, day, hour, minute, second, sign, off_h, off_m = match.groups()
    try:
        parsed = datetime(
            int(year), int(month or 1), int(day or 1), int(hour or 0), int(minute or 0), int(second or 0)
        )
    except ValueError:
        return None
    zone = ""
    if sign in ("Z", "z"):
        zone = "Z"
    elif sign:
        zone = f"{sign}{off_h or '00'}:{off_m or '00'}"
    return parsed.isoformat() + zone


def read_info(document) -> dict[str, str]:
    """Every text entry of /Info, from a PdfReader or PdfWriter."""
    info: dict[str, str] = {}
    try:
        source = document.metadata or {}
        for key in source:
            value = source[key]
            if value is not None:
                info[str(key)] = str(value)
    except Exception:  # noqa: BLE001 -- a broken /Info must not block the document
        logger.warning("Unreadable document information dictionary")
    return info


def read_xmp(document) -> bytes | None:
    try:
        root = getattr(document, "_root_object", None) or document.trailer["/Root"]
        stream = root.get("/Metadata")
        return stream.get_object().get_data() if stream is not None else None
    except Exception:  # noqa: BLE001
        return None


def ensure_info(writer: PdfWriter) -> None:
    """pypdf cannot save details to, or compress, a document with no /Info."""
    if writer._info is None:
        writer._info = writer._add_object(DictionaryObject())


def finalise(
    writer: PdfWriter,
    *,
    info: dict[str, str] | None = None,
    xmp: bytes | None = None,
    changes: dict[str, str] | None = None,
    defaults: dict[str, str] | None = None,
) -> None:
    """Write consistent metadata onto a document that is about to be saved.

    `info`/`xmp` are the source document's; left out, they are read from the
    writer itself (it was cloned). `changes` override the source, an empty
    string clearing the entry. `defaults` only fill entries the source lacks.
    """
    now = datetime.now(timezone.utc)
    if info is None:
        info = read_info(writer)
        xmp = read_xmp(writer)
    merged = {key: value for key, value in info.items() if value.strip()}

    for key, value in (defaults or {}).items():
        merged.setdefault(f"/{key.capitalize()}", value)
    for key, value in (changes or {}).items():
        name = f"/{key.capitalize()}"
        if value.strip():
            merged[name] = value.strip()
        else:
            merged.pop(name, None)

    merged["/Producer"] = PRODUCER
    merged["/ModDate"] = pdf_date(now)
    merged.setdefault("/CreationDate", pdf_date(now))

    # pypdf only adds entries, so stale ones are cleared out first.
    ensure_info(writer)
    current = writer._info.get_object()
    for key in list(current.keys()):
        del current[key]
    writer.add_metadata(merged)

    root = writer._root_object
    if xmp is None:
        if "/Metadata" in root:
            del root["/Metadata"]
        return
    stream = StreamObject()
    stream.set_data(_sync_xmp(xmp, merged, now))
    stream.update(
        {NameObject("/Type"): NameObject("/Metadata"), NameObject("/Subtype"): NameObject("/XML")}
    )
    root[NameObject("/Metadata")] = writer._add_object(stream)


def _sync_xmp(packet: bytes, info: dict[str, str], now: datetime) -> bytes:
    """Rewrite the properties XMP shares with /Info, leaving the rest alone."""
    tree = _parse_xmp(packet)
    if tree is None:
        tree = ET.fromstring(
            f'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="{RDF}"/></x:xmpmeta>'
        )
    rdf = tree if tree.tag == f"{{{RDF}}}RDF" else tree.find(f".//{{{RDF}}}RDF")

    shared = {
        f"{{{DC}}}title", f"{{{DC}}}creator", f"{{{DC}}}description", f"{{{DC}}}subject",
        f"{{{PDF}}}Keywords", f"{{{PDF}}}Producer",
        f"{{{XMP}}}CreateDate", f"{{{XMP}}}ModifyDate", f"{{{XMP}}}MetadataDate", f"{{{XMP}}}CreatorTool",
    }  # fmt: skip
    for description in rdf.findall(f"{{{RDF}}}Description"):
        for name in shared & set(description.attrib):
            del description.attrib[name]
        for child in [c for c in description if c.tag in shared]:
            description.remove(child)

    target = ET.SubElement(rdf, f"{{{RDF}}}Description", {f"{{{RDF}}}about": ""})

    def container(name: str, kind: str, values: list[str], lang: bool = False) -> None:
        holder = ET.SubElement(ET.SubElement(target, name), f"{{{RDF}}}{kind}")
        for value in values:
            item = ET.SubElement(holder, f"{{{RDF}}}li")
            item.text = _xml_text(value)
            if lang:
                item.set(f"{{{XML}}}lang", "x-default")

    def simple(name: str, value: str | None) -> None:
        if value:
            ET.SubElement(target, name).text = _xml_text(value)

    if info.get("/Title"):
        container(f"{{{DC}}}title", "Alt", [info["/Title"]], lang=True)
    if info.get("/Author"):
        container(f"{{{DC}}}creator", "Seq", [info["/Author"]])
    if info.get("/Subject"):
        container(f"{{{DC}}}description", "Alt", [info["/Subject"]], lang=True)
    if info.get("/Keywords"):
        words = [w.strip() for w in re.split(r"[,;]", info["/Keywords"]) if w.strip()]
        container(f"{{{DC}}}subject", "Bag", words)
    simple(f"{{{PDF}}}Keywords", info.get("/Keywords"))
    simple(f"{{{PDF}}}Producer", info.get("/Producer"))
    simple(f"{{{XMP}}}CreatorTool", info.get("/Creator"))
    simple(f"{{{XMP}}}CreateDate", pdf_date_to_iso(info.get("/CreationDate")))
    stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    simple(f"{{{XMP}}}ModifyDate", stamp)
    simple(f"{{{XMP}}}MetadataDate", stamp)

    body = ET.tostring(tree, encoding="utf-8")
    return (
        '<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>\n'.encode() + body + b'\n<?xpacket end="w"?>'
    )


def _parse_xmp(packet: bytes) -> ET.Element | None:
    # XMP never needs a DTD; refusing one shuts out entity-expansion attacks.
    if b"<!DOCTYPE" in packet or b"<!ENTITY" in packet:
        return None
    try:
        tree = ET.fromstring(packet.strip(b"\x00 \r\n\t"))
    except ET.ParseError:
        return None
    is_rdf = tree.tag == f"{{{RDF}}}RDF" or tree.find(f".//{{{RDF}}}RDF") is not None
    return tree if is_rdf else None


def _xml_text(value: str) -> str:
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]", "", value)

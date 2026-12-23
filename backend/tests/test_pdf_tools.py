"""The PDF tools, checked on their output files rather than on their calls."""
from __future__ import annotations

import io
import json
import zipfile

import pdfplumber
import pytest
from PIL import Image
from pypdf import PasswordType, PdfReader, PdfWriter
from pypdf.annotations import Link
from pypdf.generic import Fit, NameObject, RectangleObject, StreamObject
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from app.core.exceptions import ValidationError
from app.services import pdf_tools as t
from app.services.pdf_builder import PdfBuilder
from tests.conftest import auth

INFO = {
    "/Title": "Lease Agreement",
    "/Author": "Original Author",
    "/Creator": "Microsoft Word",
    "/Producer": "Word",
    "/CreationDate": "D:20240105090000Z",
    "/ModDate": "D:20240106090000Z",
}
XMP = b"""<?xpacket begin="" id="x"?><x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF
 xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"><rdf:Description rdf:about=""
 xmlns:pdf="http://ns.adobe.com/pdf/1.3/" xmlns:mm="http://ns.adobe.com/xap/1.0/mm/"
 pdf:Producer="Word" mm:DocumentID="keep-me"/></rdf:RDF></x:xmpmeta><?xpacket end="w"?>"""


def make(pages=4, *, size=(612, 792), rotate=0, crop=None, bookmarks=False, info=True) -> bytes:
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=size)
    for number in range(1, pages + 1):
        pdf.drawString(100, 400, f"BODY{number}")
        pdf.showPage()
    pdf.save()
    writer = PdfWriter(clone_from=buffer)
    for index, page in enumerate(writer.pages):
        if rotate:
            page.rotate(rotate)
        if crop:
            page.cropbox = RectangleObject(crop)
        if bookmarks:
            writer.add_outline_item(f"Chapter {index + 1}", index)
    if info:
        writer.add_metadata(INFO)
        stream = StreamObject()
        stream.set_data(XMP)
        stream.update({NameObject("/Type"): NameObject("/Metadata"), NameObject("/Subtype"): NameObject("/XML")})
        writer._root_object[NameObject("/Metadata")] = writer._add_object(stream)
    return save(writer)


def save(writer) -> bytes:
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def source(**kwargs):
    return t.open_pdf(make(**kwargs), "sample")


def bodies(data: bytes) -> list[str]:
    return [page.extract_text().split("BODY")[-1].strip()[:1] for page in PdfReader(io.BytesIO(data)).pages]


def everything_in(data: bytes) -> bytes:
    """Every object in the file, decoded -- including unreferenced ones."""
    reader = PdfReader(io.BytesIO(data))
    found = b""
    for number in range(1, int(reader.trailer["/Size"])):
        obj = reader.get_object(number)
        found += obj.get_data() if isinstance(obj, StreamObject) else repr(obj).encode()
    return found


def form_pdf(pages=2, name="driver") -> bytes:
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=(612, 792))
    for number in range(1, pages + 1):
        pdf.drawString(100, 400, f"BODY{number}")
        pdf.acroForm.textfield(name=f"{name}{number}", value=f"VALUE{number}", x=100, y=600, width=200, height=20)
        pdf.acroForm.checkbox(name=f"box{number}", checked=True, x=100, y=500, size=20)
        pdf.showPage()
    pdf.save()
    return buffer.getvalue()


# -- page selection -----------------------------------------------------------


def test_page_ranges():
    assert t.parse_groups("1-3, 5,8-", 10) == [[0, 1, 2], [4], [7, 8, 9]]
    assert t.parse_groups("3-1", 5) == [[2, 1, 0]]
    assert t.parse_pages("3,1,1-2", 5) == [0, 1, 2]
    assert t.parse_pages("", 2) == [0, 1]


@pytest.mark.parametrize("text", ["0", "6", "2-9", "a", "1--2", "-", ","])
def test_bad_page_ranges_are_refused(text):
    with pytest.raises(ValidationError):
        t.parse_groups(text, 5)


# -- organising ---------------------------------------------------------------


def test_extract_delete_and_organize():
    assert bodies(t.extract(source(), "4,1").data) == ["4", "1"]
    assert bodies(t.delete(source(), "2-3").data) == ["1", "4"]
    result = t.organize(source(), [(3, 90), (1, 0), (1, 0)])
    assert bodies(result.data) == ["3", "1", "1"]
    assert [p.rotation for p in PdfReader(io.BytesIO(result.data)).pages] == [90, 0, 0]
    with pytest.raises(ValidationError):
        t.delete(source(), "1-4")


def test_removed_pages_are_not_left_inside_the_file():
    writer = PdfWriter(clone_from=io.BytesIO(form_pdf(3)))
    writer.add_annotation(0, Link(rect=(10, 10, 50, 50), target_page_index=2, fit=Fit.fit()))
    writer.add_outline_item("Third", 2)
    result = t.delete(t.open_pdf(save(writer)), "3").data
    content = everything_in(result)
    assert b"BODY1" in content and b"VALUE1" in content
    assert b"BODY3" not in content
    assert b"VALUE3" not in content
    assert b"Third" not in content


def test_extract_keeps_working_form_fields_and_bookmarks():
    result = PdfReader(io.BytesIO(t.extract(t.open_pdf(form_pdf(3)), "2").data))
    assert set(result.get_fields()) == {"driver2", "box2"}
    marked = PdfReader(io.BytesIO(t.extract(source(bookmarks=True), "3-4").data))
    assert [item.title for item in marked.outline] == ["Chapter 3", "Chapter 4"]


def test_merge():
    result = t.merge([source(pages=2), source(pages=1, bookmarks=True)], title="Driver file")
    reader = PdfReader(io.BytesIO(result.data))
    assert bodies(result.data) == ["1", "2", "1"]
    assert reader.metadata.title == "Driver file"
    assert reader.metadata.author is None  # a new document, not part one renamed
    assert reader.outline
    with pytest.raises(ValidationError):
        t.merge([source()])


def test_merge_keeps_fields_of_both_forms():
    parts = [t.open_pdf(form_pdf(1, "a")), t.open_pdf(form_pdf(1, "b"))]
    reader = PdfReader(io.BytesIO(t.merge(parts, bookmarks=False).data))
    values = {str(field.get("/V")) for field in reader.get_fields().values()}
    assert "VALUE1" in values
    assert sum(len(page.get("/Annots", [])) for page in reader.pages) == 4


def unzip(result) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(result.data)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def test_split_modes():
    parts = unzip(t.split(source(), "ranges", ranges="1-2,4"))
    assert list(parts) == ["1-pages-1-2.pdf", "2-page-4.pdf"]
    assert [bodies(p) for p in parts.values()] == [["1", "2"], ["4"]]
    assert [len(bodies(p)) for p in unzip(t.split(source(pages=5), "every", every=2)).values()] == [2, 2, 1]
    assert list(unzip(t.split(source(pages=2, bookmarks=True), "bookmarks"))) == ["1-Chapter 1.pdf", "2-Chapter 2.pdf"]
    with pytest.raises(ValidationError):
        t.split(source(), "bookmarks")


def test_split_by_size_respects_the_limit():
    one = len(t._save(t._subset(source(), [0])))
    limit = one * 2.5
    parts = unzip(t.split(source(pages=5), "size", max_mb=limit / 1024 / 1024))
    assert [len(bodies(p)) for p in parts.values()] == [2, 2, 1]
    assert all(len(p) <= limit for p in parts.values())
    assert "larger than the limit" in t.split(source(), "size", max_mb=0.0001).notice


@pytest.mark.parametrize("rotate", [0, 90, 180, 270])
def test_split_in_half_follows_what_is_on_screen(rotate):
    result = t.split(source(pages=1, rotate=rotate), "half")
    pages = PdfReader(io.BytesIO(result.data)).pages
    whole = PdfReader(io.BytesIO(make(pages=1, rotate=rotate))).pages[0]
    width, height = t._shown_size(whole)
    assert [t._shown_size(page) for page in pages] == [(width / 2, height)] * 2
    assert pages[0].cropbox != pages[1].cropbox


# -- geometry -----------------------------------------------------------------


@pytest.mark.parametrize("rotate", [0, 90, 180, 270])
@pytest.mark.parametrize("crop", [None, (50, 60, 550, 700)])
def test_stamped_text_lands_where_it_was_asked_for(rotate, crop):
    """Rendered and read back, so rotation and crop are the reader's own."""
    result = t.add_text(
        source(pages=1, rotate=rotate, crop=crop), {"top-right": "@@@@"}, suffix="", font_size=20, margin=30
    )
    with pdfplumber.open(io.BytesIO(result.data)) as pdf:
        image = pdf.pages[0].to_image(resolution=72, force_mediabox=False).original.convert("L")
    width, height = image.size
    dark = image.point(lambda value: 255 if value < 120 else 0)
    # Ink in the visible top right corner, upright: wider than it is tall.
    box = dark.crop((width - 125, 20, width - 20, 65)).getbbox()
    assert box is not None
    assert (box[2] - box[0]) > (box[3] - box[1]) * 2


def test_page_numbers_count_the_chosen_pages():
    result = t.add_text(source(), {"bottom-center": "Page {page} of {pages}"}, suffix="", pages="2-4")
    texts = [page.extract_text() for page in PdfReader(io.BytesIO(result.data)).pages]
    assert "Page" not in texts[0]
    assert "Page 1 of 3" in texts[1] and "Page 3 of 3" in texts[3]


def test_unprintable_text_is_refused_not_mangled():
    with pytest.raises(ValidationError, match="cannot be printed"):
        t.add_text(source(), {"top-left": "Привет"}, suffix="")


@pytest.mark.parametrize("rotate,expected", [(0, (10, 40, 592, 762)), (90, (30, 10, 572, 772))])
def test_crop_margins_are_as_seen_on_screen(rotate, expected):
    result = t.crop(source(pages=1, rotate=rotate), top=30, right=20, bottom=40, left=10)
    box = PdfReader(io.BytesIO(result.data)).pages[0].cropbox
    assert tuple(round(float(v)) for v in box) == expected


def test_crop_refuses_to_erase_the_page():
    with pytest.raises(ValidationError):
        t.crop(source(), top=400, right=0, bottom=390, left=0)


def test_rotate_adds_to_the_existing_rotation():
    result = t.rotate(source(rotate=90), 270, "1")
    assert [p.rotation % 360 for p in PdfReader(io.BytesIO(result.data)).pages] == [0, 90, 90, 90]
    with pytest.raises(ValidationError):
        t.rotate(source(), 45)


def test_watermark_text_and_image():
    result = t.watermark(source(), text="DRAFT", pages="1-2")
    texts = [page.extract_text() for page in PdfReader(io.BytesIO(result.data)).pages]
    assert ["DRAFT" in text for text in texts] == [True, True, False, False]
    logo = io.BytesIO()
    Image.new("RGBA", (40, 20), (255, 0, 0, 128)).save(logo, "PNG")
    assert len(PdfReader(io.BytesIO(t.watermark(source(), image=logo.getvalue()).data)).pages[0].images) == 1
    with pytest.raises(ValidationError):
        t.watermark(source(), image=b"not an image")


# -- security -----------------------------------------------------------------


def test_protect_then_unlock():
    locked = t.protect(source(), open_password="secret").data
    reader = PdfReader(io.BytesIO(locked))
    assert reader.decrypt("wrong") == PasswordType.NOT_DECRYPTED
    with pytest.raises(ValidationError, match="Unlock"):
        t.open_pdf(locked)
    with pytest.raises(ValidationError, match="not correct"):
        t.unlock(locked, "wrong")
    opened = t.unlock(locked, "secret").data
    assert not PdfReader(io.BytesIO(opened)).is_encrypted
    assert bodies(opened) == ["1", "2", "3", "4"]


def test_restrictions_lift_only_with_the_permissions_password():
    locked = t.protect(source(), owner_password="owner", allow_edit=False, allow_copy=False).data
    reader = PdfReader(io.BytesIO(locked))
    assert reader.decrypt("") == PasswordType.USER_PASSWORD
    P = t.UserAccessPermissions
    assert P.PRINT in reader.user_access_permissions
    assert P.MODIFY not in reader.user_access_permissions
    assert P.EXTRACT not in reader.user_access_permissions
    with pytest.raises(ValidationError, match="permissions password"):
        t.unlock(locked, "")
    assert not PdfReader(io.BytesIO(t.unlock(locked, "owner").data)).is_encrypted


def test_restrictions_need_their_own_password():
    with pytest.raises(ValidationError):
        t.protect(source(), open_password="a", allow_edit=False)
    with pytest.raises(ValidationError):
        t.protect(source(), open_password="a", owner_password="a", allow_edit=False)


# -- flatten and compress -----------------------------------------------------


def ink(data: bytes):
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        return pdf.pages[0].to_image(resolution=72).original.convert("L")


def test_flatten_keeps_values_visible_and_removes_fields():
    result = t.flatten(t.open_pdf(form_pdf(1)))
    reader = PdfReader(io.BytesIO(result.data))
    assert not reader.get_fields()
    assert not reader.pages[0].get("/Annots")
    assert "VALUE1" in reader.pages[0].extract_text()
    # The ticked box is still ticked: there is ink where it was.
    assert ink(result.data).crop((100, 272, 120, 292)).getextrema()[0] < 120


def test_flatten_draws_values_that_had_no_appearance():
    writer = PdfWriter(clone_from=io.BytesIO(form_pdf(1)))
    for reference in writer.pages[0]["/Annots"]:
        annotation = reference.get_object()
        if annotation.get("/FT") == "/Tx":
            del annotation["/AP"]
    reader = PdfReader(io.BytesIO(t.flatten(t.open_pdf(save(writer))).data))
    assert "VALUE1" in reader.pages[0].extract_text()


def test_flatten_says_when_there_was_nothing_to_do():
    assert "no filled fields" in t.flatten(source()).notice


def test_compress_shrinks_photos_and_never_grows_a_file():
    noise = Image.effect_noise((2400, 1800), 60).convert("RGB")
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=(612, 792))
    pdf.drawImage(ImageReader(noise), 0, 0, 600, 450)
    pdf.drawString(100, 600, "BODY1")
    pdf.save()
    original = buffer.getvalue()
    result = t.compress(t.open_pdf(original), "strong")
    assert len(result.data) < len(original) / 5
    page = PdfReader(io.BytesIO(result.data)).pages[0]
    assert page.images[0].image.size == (1200, 900)
    assert "BODY1" in page.extract_text()

    small = result.data
    again = t.compress(t.open_pdf(small), "light")
    assert len(again.data) <= len(small)


# -- metadata -----------------------------------------------------------------


def check_kept(data: bytes, title="Lease Agreement"):
    reader = PdfReader(io.BytesIO(data))
    info = reader.metadata
    assert (info.title, info.author, info.creator) == (title, "Original Author", "Microsoft Word")
    assert info["/CreationDate"] == "D:20240105090000Z"
    # What changed the file, and when, is stated -- never the original's values.
    assert info.producer == "Contract Signing App"
    assert info["/ModDate"] > "D:2026"
    xmp = reader.trailer["/Root"]["/Metadata"].get_object().get_data().decode()
    assert title in xmp and "2024-01-05T09:00:00Z" in xmp and "keep-me" in xmp
    assert "Producer>Contract Signing App<" in xmp and '"Word"' not in xmp


@pytest.mark.parametrize(
    "run",
    [
        lambda s: t.rotate(s, 90),
        lambda s: t.extract(s, "1"),
        lambda s: t.crop(s, top=10, right=0, bottom=0, left=0),
        lambda s: t.watermark(s, text="X"),
        lambda s: t.flatten(s),
    ],
)
def test_tools_keep_the_original_metadata(run):
    check_kept(run(source()).data)


def test_signing_keeps_the_original_metadata():
    signed = PdfBuilder().build_final_contract(make(), [], [], title="Fallback", author="Fallback")
    check_kept(signed.pdf_bytes)
    bare = PdfBuilder().build_final_contract(make(info=False), [], [], title="Fallback")
    assert PdfReader(io.BytesIO(bare.pdf_bytes)).metadata.title is not None


def test_edit_metadata_changes_both_copies_and_clears_blanks():
    result = t.edit_metadata(source(), {"title": "New & improved <1>", "author": "", "subject": "S", "keywords": "a, b"})
    reader = PdfReader(io.BytesIO(result.data))
    assert reader.metadata.title == "New & improved <1>"
    assert reader.metadata.author is None
    xmp = reader.trailer["/Root"]["/Metadata"].get_object().get_data().decode()
    assert "New &amp; improved &lt;1&gt;" in xmp and "Original Author" not in xmp


# -- API ----------------------------------------------------------------------


@pytest.fixture
def post(api, contractor_token):
    def send(tool, data=None, options=None, files=None, headers=None):
        return api.post(
            f"/api/tools/{tool}",
            files=files or [("files", ("My file.pdf", data or make(), "application/pdf"))],
            data={"options": json.dumps(options or {})},
            headers=auth(contractor_token) if headers is None else headers,
        )

    return send


def test_api_requires_login(post):
    assert post("rotate", headers={}).status_code == 401


def test_api_runs_a_tool_and_logs_no_personal_data(api, post):
    from app.models.audit import AuditLog

    response = post("rotate", options={"angle": 90, "pages": "1"})
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/pdf"
    assert "My%20file-rotated.pdf" in response.headers["content-disposition"]
    assert response.headers["cache-control"] == "no-store"
    with api.db_factory() as db:
        entry = db.query(AuditLog).filter_by(action="pdf_tool_used").one()
        assert entry.details["tool"] == "rotate"
        assert "My file" not in json.dumps(entry.details)


def test_api_inspect(api, contractor_token):
    response = api.post(
        "/api/tools/inspect", files={"file": ("a.pdf", make(), "application/pdf")}, headers=auth(contractor_token)
    )
    body = response.json()
    assert body["page_count"] == 4
    assert body["metadata"]["title"] == "Lease Agreement"
    assert body["metadata"]["created"] == "2024-01-05T09:00:00Z"


@pytest.mark.parametrize(
    "tool,options,status",
    [("nope", {}, 404), ("rotate", {"angle": 45}, 422), ("rotate", {"typo": 1}, 422), ("extract", {}, 422)],
)
def test_api_errors_are_clear(post, tool, options, status):
    response = post(tool, options=options)
    assert response.status_code == status
    assert response.json()["message"]


def test_api_never_echoes_a_password(post):
    response = post("unlock", options={"password": "p" * 200})
    assert response.status_code == 422
    assert "ppp" not in response.text


def test_api_rejects_junk(post):
    assert post("rotate", data=b"hello").status_code == 422
    assert post("flatten", data=b"%PDF-1.7 broken").status_code == 422


ALL_TOOLS = {
    "organize": {"pages": [{"page": 2, "rotate": 90}]},
    "extract": {"pages": "1"},
    "delete": {"pages": "1"},
    "split": {"mode": "every", "every": 2},
    "rotate": {"angle": 90},
    "crop": {"top": 10},
    "page-numbers": {"format": "Page {page} of {pages}", "position": "top-left"},
    "header-footer": {"lines": {"top-left": "PTG {date}"}},
    "protect": {"open_password": "x"},
    "flatten": {},
    "compress": {"level": "strong"},
    "metadata": {"title": "T"},
    "watermark": {"text": "COPY"},
}


@pytest.mark.parametrize("tool", ALL_TOOLS)
def test_api_every_tool_answers(post, tool):
    response = post(tool, options=ALL_TOOLS[tool])
    assert response.status_code == 200, response.text
    assert response.content[:4] == (b"PK\x03\x04" if tool == "split" else b"%PDF")


def test_api_merge(post):
    files = [("files", (f"{n}.pdf", make(pages=1), "application/pdf")) for n in "ab"]
    response = post("merge", files=files)
    assert response.status_code == 200 and response.headers["x-page-count"] == "2"

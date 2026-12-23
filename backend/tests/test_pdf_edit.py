"""Filling, signing, forms, redaction, Bates numbers, bookmarks and pictures."""
from __future__ import annotations

import io
import json
import zipfile

import pdfplumber
import pytest
from PIL import Image, ImageChops
from pypdf import PdfReader, PdfWriter
from pypdf.annotations import Link
from pypdf.generic import DictionaryObject, Fit, NameObject
from reportlab.pdfgen import canvas

from app.core.exceptions import ValidationError
from app.services import pdf_edit as e
from app.services import pdf_images as im
from app.services import pdf_tools as t
from tests.conftest import auth
from tests.test_pdf_tools import check_kept, everything_in, form_pdf, make, save

ROTATIONS = pytest.mark.parametrize("rotate", [0, 90, 180, 270])
CROP = (40, 50, 560, 720)


def opened(data: bytes, name="sample"):
    return t.open_pdf(data, name)


def text_of(data: bytes) -> list[str]:
    return [page.extract_text() for page in PdfReader(io.BytesIO(data)).pages]


def rendered(data: bytes, page=0):
    with im.opened(data) as document:
        return im.render(document, page, 72).convert("RGB")


def picture(color=(200, 0, 0), size=(60, 40), kind="PNG", **extra) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, kind, **extra)
    return buffer.getvalue()


def red_area(image):
    red, green, _ = image.convert("RGB").split()
    return ImageChops.subtract(red, green).point(lambda v: 255 if v > 100 else 0).getbbox()


# -- placing things -----------------------------------------------------------


@ROTATIONS
def test_items_land_where_they_were_placed(rotate):
    """On cropped and rotated pages alike, judged from the rendered page."""
    source = opened(make(pages=1, rotate=rotate, crop=CROP))
    item = e.Item(page=1, kind="image", x=30, y=60, w=60, h=40)
    result = e.add_items(source, [item], [picture()])
    box = red_area(rendered(result.data))
    assert box == pytest.approx((30, 60, 90, 100), abs=2)


def test_text_check_and_highlight():
    items = [
        e.Item(1, "text", 100, 100, 200, 30, text="Line one\nLine two", bold=True, size=14),
        e.Item(1, "check", 100, 200, 20, 20),
        e.Item(1, "cross", 140, 200, 20, 20),
        e.Item(1, "box", 180, 200, 20, 20),
        e.Item(1, "highlight", 100, 300, 100, 20, color="#ffdd00"),
    ]
    data = e.add_items(opened(make(pages=2)), items, []).data
    assert "Line one" in text_of(data)[0] and "Line two" in text_of(data)[0]
    assert "Line one" not in text_of(data)[1]
    page = rendered(data)
    for x in (100, 140, 180):
        assert page.crop((x, 200, x + 20, 220)).convert("L").getextrema()[0] < 120
    assert page.getpixel((150, 310))[2] < 200 and "BODY1" in text_of(data)[0]
    check_kept(e.add_items(opened(make()), items, []).data)


def test_bad_items_are_refused():
    with pytest.raises(ValidationError):
        e.add_items(opened(make()), [], [])
    with pytest.raises(ValidationError, match="Page 9"):
        e.add_items(opened(make()), [e.Item(9, "check", 0, 0, 10, 10)], [])
    with pytest.raises(ValidationError, match="picture"):
        e.add_items(opened(make()), [e.Item(1, "image", 0, 0, 10, 10, image=1)], [picture()])


# -- forms --------------------------------------------------------------------


def test_fields_are_listed_where_they_are_shown():
    fields = {field["name"]: field for field in t.inspect(form_pdf(1), "f")["fields"]}
    text = fields["driver1"]
    assert (text["type"], text["value"]) == ("text", "VALUE1")
    assert (text["x"], text["y"], text["w"], text["h"]) == pytest.approx((100, 172, 200, 20), abs=2)
    assert fields["box1"]["type"] == "checkbox" and fields["box1"]["value"] == fields["box1"]["on"]


def test_fill_and_keep_fields():
    result = e.fill_and_sign(opened(form_pdf(2)), {"driver1": "Jane (Doe) é", "box1": ""}, [], [], lock=False)
    reader = PdfReader(io.BytesIO(result.data))
    fields = reader.get_fields()
    assert fields["driver1"]["/V"] == "Jane (Doe) é"
    assert fields["box1"]["/V"] == "/Off"
    assert fields["driver2"]["/V"] == "VALUE2"
    # The new value is what a reader draws, not just what is stored.
    locked = text_of(t.flatten(opened(result.data)).data)[0]
    assert "Jane (Doe) é" in locked and "VALUE1" not in locked


def test_fill_sign_and_lock():
    sign = e.Item(1, "image", 100, 600, 60, 40)
    result = e.fill_and_sign(opened(form_pdf(1)), {"driver1": "Jane Doe"}, [sign], [picture()])
    reader = PdfReader(io.BytesIO(result.data))
    assert not reader.get_fields()
    assert "Jane Doe" in reader.pages[0].extract_text()
    assert red_area(rendered(result.data)) == pytest.approx((100, 600, 160, 640), abs=2)
    assert result.suffix == "-signed"


def test_unknown_field_and_no_form_are_refused():
    with pytest.raises(ValidationError, match="no field"):
        e.fill_and_sign(opened(form_pdf(1)), {"nope": "x"}, [], [])
    with pytest.raises(ValidationError, match="no form"):
        e.fill_and_sign(opened(make()), {"a": "x"}, [], [])


@ROTATIONS
def test_created_fields_work_and_sit_upright(rotate):
    source = opened(make(pages=1, rotate=rotate, crop=CROP))
    fields = [
        e.NewField(1, "text", "Full name", 50, 60, 220, 24, []),
        e.NewField(1, "checkbox", "Agree", 50, 100, 18, 18, []),
        e.NewField(1, "dropdown", "Carrier", 50, 140, 120, 22, ["PTG", "OSY"], True),
        e.NewField(1, "multiline", "Notes", 50, 180, 200, 60, []),
        e.NewField(1, "text", "Full name", 50, 260, 200, 24, []),
    ]
    made = e.create_fields(source, fields).data
    listed = {field["name"]: field for field in t.inspect(made, "f")["fields"]}
    assert set(listed) == {"Full name", "Agree", "Carrier", "Notes", "Full name 2"}
    name = listed["Full name"]
    assert (name["x"], name["y"], name["w"], name["h"]) == pytest.approx((50, 60, 220, 24), abs=0.1)
    assert [option["value"] for option in listed["Carrier"]["options"]] == ["PTG", "OSY"]

    values = {"Full name": "MMMMMMMM", "Agree": listed["Agree"]["on"], "Carrier": "OSY", "Notes": "word " * 40}
    filled = e.fill_and_sign(opened(made), values, [], []).data
    page = rendered(filled).convert("L").point(lambda v: 255 if v < 110 else 0)
    ink = page.crop((53, 63, 267, 81)).getbbox()
    assert ink is not None and (ink[2] - ink[0]) > (ink[3] - ink[1]) * 3  # upright
    assert page.crop((53, 103, 65, 115)).getbbox() is not None  # ticked


def test_radio_buttons_choose_one():
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=(612, 792))
    for index, value in enumerate(("w2", "c1099")):
        pdf.acroForm.radio(name="kind", value=value, selected=index == 0, x=100 + 50 * index, y=600, size=20)
    pdf.showPage()
    pdf.save()
    states = {f["on"] for f in t.inspect(buffer.getvalue(), "f")["fields"]}
    assert len(states) == 2
    filled = e.fill_and_sign(opened(buffer.getvalue()), {"kind": "/c1099"}, [], [], lock=False).data
    widgets = [a.get_object() for a in PdfReader(io.BytesIO(filled)).pages[0]["/Annots"]]
    assert sorted(w["/AS"] for w in widgets) == ["/Off", "/c1099"]


def test_comb_field_limits_length():
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=(612, 792))
    pdf.acroForm.textfield(name="ssn", x=100, y=600, width=180, height=20, maxlen=9, fieldFlags="comb")
    pdf.showPage()
    pdf.save()
    result = e.fill_and_sign(opened(buffer.getvalue()), {"ssn": "123456789"}, [], [])
    with pdfplumber.open(io.BytesIO(result.data)) as pdf:
        xs = [char["x0"] for char in pdf.pages[0].chars]
    assert len(xs) == 9 and all(b - a == pytest.approx(20, abs=0.5) for a, b in zip(xs, xs[1:]))
    with pytest.raises(ValidationError, match="at most 9"):
        e.fill_and_sign(opened(buffer.getvalue()), {"ssn": "1234567890"}, [], [])


# -- redaction ----------------------------------------------------------------

SECRET = "123-45-6789"


def secret_pdf(rotate=0) -> bytes:
    """The number is everywhere a careless redaction would leave it."""
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=(612, 792))
    pdf.drawString(100, 700, f"SSN: {SECRET}")
    pdf.drawString(100, 500, "PUBLIC LINE")
    pdf.acroForm.textfield(name="ssn", value=SECRET, x=100, y=600, width=200, height=20)
    pdf.showPage()
    pdf.drawString(100, 700, "SECOND PAGE")
    pdf.showPage()
    pdf.save()
    writer = PdfWriter(clone_from=buffer)
    writer.add_metadata({"/Title": f"File {SECRET}", "/Author": "Safety office"})
    writer.add_outline_item(f"Driver {SECRET}", 0)
    writer.add_outline_item("Second", 1)
    writer.add_attachment("notes.txt", SECRET.encode())
    writer.add_annotation(1, Link(rect=(10, 10, 50, 50), target_page_index=0, fit=Fit.fit()))
    writer.pages[0][NameObject("/PieceInfo")] = DictionaryObject({NameObject("/X"): NameObject("/" + SECRET)})
    if rotate:
        for page in writer.pages:
            page.rotate(rotate)
    return save(writer)


@ROTATIONS
def test_redaction_removes_the_text_for_good(rotate):
    data = secret_pdf(rotate)
    assert SECRET.encode() in everything_in(data)
    source = opened(data)
    found = im.find_text(source, SECRET)
    assert {match["page"] for match in found} == {1}
    field = t.form_fields(source)[0]
    boxes = [e.Box(**match) for match in found] + [e.Box(1, *(field[k] for k in "xywh"))]
    result = e.redact(source, boxes)

    assert SECRET.encode() not in everything_in(result.data)
    assert SECRET.encode() not in result.data
    reader = PdfReader(io.BytesIO(result.data))
    assert reader.pages[0].extract_text().strip() == ""
    assert "SECOND PAGE" in reader.pages[1].extract_text()
    assert reader.metadata.title is None and reader.metadata.author == "Safety office"
    assert [item.title for item in reader.outline] == ["Second"]
    # Blacked out where asked, still readable elsewhere.
    page = rendered(result.data)
    for box in boxes:
        centre = (round(box.x + box.w / 2), round(box.y + box.h / 2))
        assert max(page.getpixel(centre)) < 40
    whole = page.convert("L").point(lambda v: 255 if v < 120 else 0)
    assert whole.getbbox() is not None


def test_redaction_warns_about_the_same_text_elsewhere():
    source = opened(make(pages=2, info=False))
    writer = PdfWriter(clone_from=io.BytesIO(secret_pdf()))
    writer.append(io.BytesIO(secret_pdf()))
    source = opened(save(writer))
    first = [e.Box(**match) for match in im.find_text(source, SECRET) if match["page"] == 1]
    assert "page 3" in e.redact(source, first).notice


def test_find_is_case_insensitive_by_default():
    source = opened(make(pages=3))
    assert len(im.find_text(source, "body")) == 3
    assert im.find_text(source, "body", match_case=True) == []


# -- Bates numbers and bookmarks ----------------------------------------------


def test_bates_runs_across_files():
    one = e.bates([opened(make(pages=2))], prefix="PTG-", start=7, digits=4)
    assert "PTG-0007" in text_of(one.data)[0] and "PTG-0008" in text_of(one.data)[1]
    both = e.bates([opened(make(pages=2), "a"), opened(make(pages=1), "b")], prefix="PTG", digits=3)
    with zipfile.ZipFile(io.BytesIO(both.data)) as archive:
        assert archive.namelist() == ["01-a-bates.pdf", "02-b-bates.pdf"]
        assert "PTG003" in text_of(archive.read("02-b-bates.pdf"))[0]
    assert both.notice == "Numbered PTG001 to PTG003."


def test_bookmarks_are_replaced_and_nested():
    entries = [("Licence", 1, 0), ("Front", 1, 1), ("Back", 2, 1), ("Medical card", 3, 0)]
    data = e.set_bookmarks(opened(make(bookmarks=True)), entries).data
    listed = t.inspect(data, "f")["outline"]
    assert [(b["title"], b["page"], b["level"]) for b in listed] == entries
    assert b"Chapter 1" not in everything_in(data)
    check_kept(data)
    assert t.inspect(e.set_bookmarks(opened(data), []).data, "f")["outline"] == []
    with pytest.raises(ValidationError):
        e.set_bookmarks(opened(make()), [("X", 99, 0)])


# -- pictures -----------------------------------------------------------------


def test_pages_to_pictures():
    one = im.to_images(opened(make()), pages="2", format="png", dpi=72)
    assert one.media_type == "image/png" and Image.open(io.BytesIO(one.data)).size == (612, 792)
    several = im.to_images(opened(make(rotate=90)), dpi=72)
    with zipfile.ZipFile(io.BytesIO(several.data)) as archive:
        assert archive.namelist() == [f"page-{n}.jpg" for n in range(1, 5)]
        assert Image.open(io.BytesIO(archive.read("page-1.jpg"))).size == (792, 612)


def test_filled_answers_show_in_pictures():
    data = im.to_images(opened(form_pdf(1)), dpi=72, format="png").data
    area = Image.open(io.BytesIO(data)).convert("L").crop((102, 174, 160, 190))
    assert area.getextrema()[0] < 100


def test_pictures_to_pdf_and_back():
    exif = Image.Exif()
    exif[0x0112] = 6  # stored sideways
    exif[0x010F] = "SecretCamera"
    photo = picture(size=(300, 200), kind="JPEG", exif=exif)
    result = im.from_images([("a", photo), ("b", picture(size=(400, 200)))], title="Scans")
    reader = PdfReader(io.BytesIO(result.data))
    assert [tuple(map(float, page.mediabox[2:])) for page in reader.pages] == [(612, 792), (792, 612)]
    assert reader.metadata.title == "Scans"
    assert b"SecretCamera" not in everything_in(result.data)
    fitted = PdfReader(io.BytesIO(im.from_images([("b", picture(size=(400, 200)))], size="fit").data))
    assert tuple(map(float, fitted.pages[0].mediabox[2:])) == (300, 150)
    taken = im.to_images(opened(result.data), mode="embedded")
    assert taken.page_count == 2
    with pytest.raises(ValidationError, match="no pictures"):
        im.to_images(opened(make()), mode="embedded")
    with pytest.raises(ValidationError, match="could not be read"):
        im.from_images([("x", b"nope")])


# -- API ----------------------------------------------------------------------

BOX = {"page": 1, "x": 50, "y": 50, "w": 100, "h": 30}


@pytest.mark.parametrize(
    "tool,options,kind",
    [
        ("edit", {"items": [{**BOX, "kind": "text", "text": "Hi"}, {**BOX, "kind": "image"}]}, b"%PDF"),
        ("fill-sign", {"items": [{**BOX, "kind": "image"}]}, b"%PDF"),
        ("create-form", {"fields": [{**BOX, "kind": "text", "name": "Name"}]}, b"%PDF"),
        ("redact", {"boxes": [BOX]}, b"%PDF"),
        ("bates", {"prefix": "PTG"}, b"%PDF"),
        ("bookmarks", {"entries": [{"title": "A", "page": 1}]}, b"%PDF"),
        ("pdf-to-images", {"format": "png", "dpi": 72, "pages": "1"}, b"\x89PNG"),
    ],
)
def test_api_every_tool_answers(api, contractor_token, tool, options, kind):
    response = api.post(
        f"/api/tools/{tool}",
        files=[("files", ("f.pdf", make(), "application/pdf")), ("images", ("s.png", picture(), "image/png"))],
        data={"options": json.dumps(options)},
        headers=auth(contractor_token),
    )
    assert response.status_code == 200, response.text
    assert response.content[:4] == kind[:4]


def test_api_images_to_pdf_and_find(api, contractor_token):
    headers = auth(contractor_token)
    response = api.post("/api/tools/images-to-pdf", files=[("files", ("s.png", picture(), "image/png"))], headers=headers)
    assert response.status_code == 200 and response.content[:4] == b"%PDF"
    assert "s.pdf" in response.headers["content-disposition"]
    found = api.post(
        "/api/tools/find",
        files={"file": ("f.pdf", make(), "application/pdf")},
        data={"text": "BODY2"},
        headers=headers,
    )
    assert [match["page"] for match in found.json()["matches"]] == [2]


def test_api_refuses_a_silly_box(api, contractor_token):
    response = api.post(
        "/api/tools/redact",
        files=[("files", ("f.pdf", make(), "application/pdf"))],
        data={"options": json.dumps({"boxes": [{**BOX, "w": -5}]})},
        headers=auth(contractor_token),
    )
    assert response.status_code == 422

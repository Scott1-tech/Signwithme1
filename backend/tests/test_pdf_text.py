"""Changing words already in a document, typed or scanned."""
from __future__ import annotations

import io
import shutil

import pypdfium2 as pdfium
import pytest
from PIL import Image, ImageChops
from pypdf import PdfReader, PdfWriter
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas

from app.core.exceptions import ValidationError
from app.services import pdf_edit, pdf_metadata, pdf_scan, pdf_text, pdf_tools
from app.services.pdf_text import Change
from tests.conftest import auth

needs_ocr = pytest.mark.skipif(shutil.which("tesseract") is None, reason="tesseract is not installed")


def make(draw, size=(400, 300)) -> bytes:
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=size)
    draw(pdf)
    pdf.save()
    return buffer.getvalue()


def simple(pdf) -> None:
    pdf.setFont("Helvetica", 12)
    pdf.drawString(40, 250, "Total miles: 530 driven")
    pdf.setFont("Times-Roman", 12)
    pdf.drawString(40, 200, "Payment is due in thirty days")


def lines(data: bytes) -> list[dict]:
    return pdf_text.list_text(pdf_tools.open_pdf(data), 1)


def change(data: bytes, old: str, new: str, reader=lines):
    line = next(item for item in reader(data) if old in item["text"])
    changed = Change(1, line["index"], line["text"], line["text"].replace(old, new, 1))
    return pdf_edit.add_items(pdf_tools.open_pdf(data), [], [], [changed])


def text(data: bytes) -> str:
    return pdfium.PdfDocument(data)[0].get_textpage().get_text_bounded()


def picture(data: bytes, scale: float = 2) -> Image.Image:
    return pdfium.PdfDocument(data)[0].render(scale=scale).to_pil().convert("RGB")


def test_changed_word_replaces_the_old_one_and_nothing_else_moves():
    data = make(simple)
    result = change(data, "530", "1,245").data
    assert "Total miles: 1,245 driven" in text(result) and "530" not in text(result)
    # Everything left of the change, and every other line, is pixel for pixel the same.
    difference = ImageChops.difference(picture(data), picture(result)).getbbox()
    start = 2 * (40 + stringWidth("Total miles: ", "Helvetica", 12)) - 1
    assert difference[0] >= start and difference[3] <= 2 * (300 - 245)


def test_new_words_keep_font_size_and_baseline():
    before = make(simple)
    after = change(before, "thirty", "sixty").data
    old, new = (next(i for i in lines(d) if "Payment" in i["text"]) for d in (before, after))
    assert new["text"].startswith("Payment is due in")
    assert (old["size"], old["baseline"], old["family"]) == (new["size"], new["baseline"], new["family"])


def test_a_letter_missing_from_the_files_own_font_is_still_visible():
    def draw(pdf):
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont

        path = pdf_text._family_file("LiberationSerif", False, False)
        if path is None:
            pytest.skip("fonts are not installed")
        pdfmetrics.registerFont(TTFont("subset-test", str(path)))
        pdf.setFont("subset-test", 14)
        pdf.drawString(40, 200, "Ohio")

    data = make(draw)
    result = change(data, "Ohio", "Ohio Zone").data
    assert "Ohio Zone" in text(result)
    box = ImageChops.difference(picture(data), picture(result)).getbbox()
    assert box and box[2] - box[0] > 40


def test_a_longer_line_is_not_cut_off_by_its_table_cell():
    def draw(pdf):
        pdf.saveState()
        path = pdf.beginPath()
        path.rect(38, 190, 40, 20)
        pdf.clipPath(path, stroke=0)
        pdf.setFont("Helvetica", 12)
        pdf.drawString(40, 195, "24.0")
        pdf.restoreState()

    data = make(draw)
    result = change(data, "24.0", "24.0 metric tons").data
    assert ImageChops.difference(picture(data), picture(result)).getbbox()[2] > 2 * 100
    assert "24.0 metric tons" in text(result)


def test_text_under_a_picture_or_off_the_page_is_not_offered():
    def draw(pdf):
        pdf.drawString(40, 200, "covered words")
        from reportlab.lib.utils import ImageReader

        pdf.drawImage(ImageReader(Image.new("RGB", (20, 20), "white")), 20, 180, 200, 60)
        pdf.drawString(40, 100, "visible words")
        pdf.drawString(40, -50, "outside words")

    assert [item["text"] for item in lines(make(draw))] == ["visible words"]


def test_wrong_file_is_refused():
    with pytest.raises(ValidationError, match="not found"):
        pdf_edit.add_items(pdf_tools.open_pdf(make(simple)), [], [], [Change(1, 0, "Other", "New")])


def test_metadata_is_kept_and_the_change_is_dated():
    writer = PdfWriter(clone_from=io.BytesIO(make(simple)))
    writer.add_metadata({"/Title": "Trip", "/Author": "Office", "/CreationDate": "D:20240105090000Z", "/ModDate": "D:20240106090000Z"})
    buffer = io.BytesIO()
    writer.write(buffer)
    info = PdfReader(io.BytesIO(change(buffer.getvalue(), "530", "600").data)).metadata
    assert (info["/Title"], info["/Author"], info["/CreationDate"]) == ("Trip", "Office", "D:20240105090000Z")
    assert info["/ModDate"] > "D:2025" and info["/Producer"] == pdf_metadata.PRODUCER


def without_info(data: bytes) -> bytes:
    writer = PdfWriter(clone_from=io.BytesIO(data))
    writer._info = None
    buffer = io.BytesIO()
    writer.write(buffer)
    assert "/Info" not in PdfReader(io.BytesIO(buffer.getvalue())).trailer
    return buffer.getvalue()


@pytest.mark.parametrize("tool", ["rotate", "compress", "flatten"])
def test_a_file_with_no_details_at_all_still_works(tool):
    source = pdf_tools.open_pdf(without_info(make(simple)))
    result = {"rotate": lambda: pdf_tools.rotate(source, 90), "compress": lambda: pdf_tools.compress(source), "flatten": lambda: pdf_tools.flatten(source)}[tool]()
    assert pdf_tools.open_pdf(result.data).page_count == 1


def test_names_ended_by_a_zero_byte_are_read_correctly():
    from pypdf.generic import read_object

    array = read_object(io.BytesIO(b"[/Indexed /DeviceRGB\x00255 <0000>]"), None)
    assert array[:3] == ["/Indexed", "/DeviceRGB", 255]


# -- scans -------------------------------------------------------------------


def scan(tilt: float = 0) -> bytes:
    image = pdfium.PdfDocument(make(simple))[0].render(scale=300 / 72).to_pil().convert("RGB")
    if tilt:
        image = image.rotate(tilt, resample=Image.BICUBIC, fillcolor="white")
    buffer = io.BytesIO()
    image.save(buffer, "PDF", resolution=300)
    return buffer.getvalue()


def scan_lines(data: bytes) -> list[dict]:
    found, is_scan = pdf_scan.list_lines(pdf_tools.open_pdf(data), 1)
    assert is_scan
    return found


def test_typed_pages_are_not_treated_as_scans():
    found, is_scan = pdf_scan.list_lines(pdf_tools.open_pdf(make(simple)), 1)
    assert not is_scan and len(found) == 2


@needs_ocr
@pytest.mark.parametrize("tilt", [0, 1.0])
def test_a_word_on_a_scan_can_be_changed(tilt):
    data = scan(tilt)
    result = change(data, "thirty", "sixty", scan_lines)
    assert "typed over the picture" in result.notice
    after = " ".join(item["text"] for item in scan_lines_after(result.data))
    assert "sixty" in after and "thirty" not in after and "Total miles: 530" in after


def scan_lines_after(data: bytes) -> list[dict]:
    """What is seen on the page now, read again from a fresh picture of it."""
    buffer = io.BytesIO()
    picture(data, 300 / 72).save(buffer, "PDF", resolution=300)
    return scan_lines(buffer.getvalue())


@needs_ocr
def test_old_words_do_not_stay_in_the_hidden_text_of_a_scan():
    writer = PdfWriter(clone_from=io.BytesIO(scan()))

    def hidden(pdf):
        line = pdf.beginText(40, 200)
        line.setFont("Times-Roman", 12)
        line.setTextRenderMode(3)
        line.textOut("Payment is due in thirty days")
        pdf.drawText(line)

    writer.pages[0].merge_page(PdfReader(io.BytesIO(make(hidden))).pages[0])
    buffer = io.BytesIO()
    writer.write(buffer)
    assert "thirty" in text(buffer.getvalue())
    result = text(change(buffer.getvalue(), "thirty", "sixty", scan_lines).data)
    assert "thirty" not in result and "sixty" in result and "Payment" in result


# -- through the API ---------------------------------------------------------


def test_reading_and_changing_through_the_api(api, contractor_token):
    import json

    files = {"file": ("trip.pdf", make(simple), "application/pdf")}
    answer = api.post("/api/tools/text", files=files, data={"page": "1"}, headers=auth(contractor_token)).json()
    line = next(item for item in answer["lines"] if "530" in item["text"])
    assert answer["scan"] is False
    options = {"items": [], "changes": [{"page": 1, "index": line["index"], "old": line["text"], "new": "Total miles: 99"}]}
    response = api.post(
        "/api/tools/edit", files=[("files", ("trip.pdf", make(simple), "application/pdf"))],
        data={"options": json.dumps(options)}, headers=auth(contractor_token),
    )
    assert response.status_code == 200, response.text
    assert "Total miles: 99" in text(response.content)


def test_reading_needs_a_signed_in_user(api):
    files = {"file": ("trip.pdf", make(simple), "application/pdf")}
    assert api.post("/api/tools/text", files=files).status_code in (401, 403)

"""PDF tools: upload, process, download.

Files are handled in memory and returned in the response. They are never stored
and never linked to a contract, so a tool cannot alter a signed record.
"""
from __future__ import annotations

import json
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field
from pydantic import ValidationError as SchemaError
from sqlalchemy.orm import Session

from app.api.deps import PDF_MAGIC
from app.config import settings
from app.core.database import get_db
from app.core.exceptions import NotFoundError, ValidationError
from app.core.security import client_ip, get_current_user
from app.models.user import User
from app.services import audit, pdf_edit, pdf_images, pdf_scan, pdf_text, pdf_tools

router = APIRouter(prefix="/api/tools", tags=["tools"])

MAX_FILES = 20


class Options(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Pages(Options):
    pages: str = Field("", max_length=2000)


class MergeOptions(Options):
    title: str = Field("", max_length=300)
    bookmarks: bool = True


class PageMove(Options):
    page: int
    rotate: int = 0


class OrganizeOptions(Options):
    pages: list[PageMove] = Field(max_length=pdf_tools.MAX_PAGES)


class SplitOptions(Options):
    mode: Literal["ranges", "every", "bookmarks", "size", "half"] = "every"
    ranges: str = Field("", max_length=2000)
    every: int = Field(1, ge=1)
    max_mb: float = Field(5, gt=0, le=500)
    direction: Literal["vertical", "horizontal"] = "vertical"


class RotateOptions(Pages):
    angle: int = 90


class CropOptions(Pages):
    top: float = Field(0, ge=0, le=5000)
    right: float = Field(0, ge=0, le=5000)
    bottom: float = Field(0, ge=0, le=5000)
    left: float = Field(0, ge=0, le=5000)


class PageNumberOptions(Pages):
    format: Literal["{page}", "Page {page}", "{page} of {pages}", "Page {page} of {pages}"] = "{page}"
    position: str = "bottom-center"
    start: int = Field(1, ge=0, le=100_000)
    font_size: float = Field(10, ge=6, le=48)
    margin: float = Field(28, ge=5, le=200)


class HeaderFooterOptions(Pages):
    lines: dict[str, str] = Field(default_factory=dict, max_length=6)
    font_size: float = Field(10, ge=6, le=48)
    margin: float = Field(28, ge=5, le=200)


class WatermarkOptions(Pages):
    text: str = Field("", max_length=120)
    opacity: float = Field(0.2, ge=0.05, le=1)
    angle: float = Field(45, ge=-180, le=180)
    scale: float = Field(0.6, ge=0.1, le=1)
    color: str = "#808080"


class ProtectOptions(Options):
    open_password: str = Field("", max_length=127)
    owner_password: str = Field("", max_length=127)
    allow_print: bool = True
    allow_copy: bool = True
    allow_edit: bool = True


class UnlockOptions(Options):
    password: str = Field("", max_length=127)


class CompressOptions(Options):
    level: Literal["light", "balanced", "strong"] = "balanced"


class MetadataOptions(Options):
    title: str = Field("", max_length=500)
    author: str = Field("", max_length=500)
    subject: str = Field("", max_length=1000)
    keywords: str = Field("", max_length=1000)


class Placed(Options):
    """A rectangle in points, from the top left of the page as displayed."""

    page: int = Field(ge=1)
    x: float = Field(ge=-1000, le=20_000)
    y: float = Field(ge=-1000, le=20_000)
    w: float = Field(gt=0, le=20_000)
    h: float = Field(gt=0, le=20_000)


class ItemIn(Placed):
    kind: Literal["text", "image", "check", "cross", "box", "highlight"]
    text: str = Field("", max_length=5000)
    size: float = Field(12, ge=4, le=200)
    color: str = "#111827"
    bold: bool = False
    image: int = Field(0, ge=0)


class ItemsOptions(Options):
    items: list[ItemIn] = Field(default_factory=list, max_length=1000)


class ChangeIn(Options):
    page: int = Field(ge=1)
    index: int = Field(ge=0)
    old: str = Field(max_length=5000)
    new: str = Field(max_length=5000)


class EditOptions(ItemsOptions):
    changes: list[ChangeIn] = Field(default_factory=list, max_length=2000)


class FillOptions(ItemsOptions):
    values: dict[str, str] = Field(default_factory=dict, max_length=3000)
    lock: bool = True


class FieldIn(Placed):
    kind: Literal["text", "multiline", "checkbox", "dropdown"]
    name: str = Field("", max_length=100)
    options: list[str] = Field(default_factory=list, max_length=200)
    required: bool = False


class FormOptions(Options):
    fields: list[FieldIn] = Field(default_factory=list, max_length=1000)


class RedactOptions(Options):
    boxes: list[Placed] = Field(default_factory=list, max_length=3000)


class BatesOptions(Options):
    prefix: str = Field("", max_length=40)
    suffix: str = Field("", max_length=40)
    start: int = Field(1, ge=0, le=999_999_999)
    digits: int = Field(6, ge=1, le=12)
    position: str = "bottom-right"
    font_size: float = Field(10, ge=6, le=48)


class BookmarkIn(Options):
    title: str = Field(max_length=300)
    page: int
    level: int = Field(0, ge=0, le=5)


class BookmarkOptions(Options):
    entries: list[BookmarkIn] = Field(default_factory=list, max_length=2000)


class ToImagesOptions(Pages):
    mode: Literal["pages", "embedded"] = "pages"
    format: Literal["jpg", "png"] = "jpg"
    dpi: Literal[72, 150, 300] = 150


class FromImagesOptions(Options):
    size: Literal["letter", "a4", "fit"] = "letter"
    margin: float = Field(0, ge=0, le=144)
    title: str = Field("", max_length=300)


def _items(items: list[ItemIn]) -> list[pdf_edit.Item]:
    return [pdf_edit.Item(**item.model_dump()) for item in items]


def _page_numbers(source, o: PageNumberOptions):
    return pdf_tools.add_text(
        source,
        {o.position: o.format},
        suffix="-numbered",
        font_size=o.font_size,
        margin=o.margin,
        pages=o.pages,
        start=o.start,
    )


# Tools that take exactly one readable PDF: name -> (options, function).
SINGLE = {
    "organize": (OrganizeOptions, lambda s, o: pdf_tools.organize(s, [(p.page, p.rotate) for p in o.pages])),
    "extract": (Pages, lambda s, o: pdf_tools.extract(s, o.pages)),
    "delete": (Pages, lambda s, o: pdf_tools.delete(s, o.pages)),
    "split": (SplitOptions, lambda s, o: pdf_tools.split(s, **o.model_dump())),
    "rotate": (RotateOptions, lambda s, o: pdf_tools.rotate(s, o.angle, o.pages)),
    "crop": (CropOptions, lambda s, o: pdf_tools.crop(s, **o.model_dump())),
    "page-numbers": (PageNumberOptions, _page_numbers),
    "header-footer": (
        HeaderFooterOptions,
        lambda s, o: pdf_tools.add_text(
            s, o.lines, suffix="-labelled", font_size=o.font_size, margin=o.margin, pages=o.pages
        ),
    ),
    "protect": (ProtectOptions, lambda s, o: pdf_tools.protect(s, **o.model_dump())),
    "flatten": (Options, lambda s, o: pdf_tools.flatten(s)),
    "compress": (CompressOptions, lambda s, o: pdf_tools.compress(s, o.level)),
    "create-form": (
        FormOptions,
        lambda s, o: pdf_edit.create_fields(s, [pdf_edit.NewField(**f.model_dump()) for f in o.fields]),
    ),
    "redact": (RedactOptions, lambda s, o: pdf_edit.redact(s, [pdf_edit.Box(**b.model_dump()) for b in o.boxes])),
    "bookmarks": (
        BookmarkOptions,
        lambda s, o: pdf_edit.set_bookmarks(s, [(e.title, e.page, e.level) for e in o.entries]),
    ),
    "pdf-to-images": (ToImagesOptions, lambda s, o: pdf_images.to_images(s, **o.model_dump())),
    "metadata": (MetadataOptions, lambda s, o: pdf_tools.edit_metadata(s, o.model_dump())),
}


SPECIAL = ("merge", "watermark", "unlock", "bates", "fill-sign", "edit", "images-to-pdf")
SEVERAL = ("merge", "bates", "images-to-pdf")
EXTENSIONS = {pdf_tools.PDF_TYPE: "pdf", pdf_tools.ZIP_TYPE: "zip", "image/png": "png", "image/jpeg": "jpg"}


def _read(files: list[UploadFile], *, pdf: bool = True) -> list[tuple[str, bytes]]:
    if len(files) > MAX_FILES:
        raise ValidationError(f"Add at most {MAX_FILES} files")
    result = []
    total = 0
    for file in files:
        data = file.file.read(settings.max_upload_bytes - total + 1)
        total += len(data)
        if total > settings.max_upload_bytes:
            raise ValidationError(f"Files exceed the {settings.max_upload_bytes // (1024 * 1024)}MB limit")
        name = pdf_tools.safe_name((file.filename or "document").rsplit(".", 1)[0])
        # Some producers put a few bytes before the header; readers allow it.
        if pdf and PDF_MAGIC not in data[:1024]:
            raise ValidationError(f"{name} is not a valid PDF")
        result.append((name, data))
    return result


def _options(model: type[Options], raw: str) -> Options:
    try:
        return model.model_validate(json.loads(raw or "{}"))
    except json.JSONDecodeError as exc:
        raise ValidationError("Options are not valid JSON") from exc
    except SchemaError as exc:
        # Never echo the input back: options can hold a password.
        first = exc.errors(include_input=False, include_url=False)[0]
        where = ".".join(str(part) for part in first["loc"])
        raise ValidationError(f"{where}: {first['msg']}" if where else first["msg"]) from None


# Plain `def` routes: PDF work is CPU-bound and belongs in the thread pool, not
# on the event loop.
@router.post("/inspect")
def inspect_pdf(file: UploadFile = File(...), user: User = Depends(get_current_user)) -> dict:
    [(name, data)] = _read([file])
    return pdf_tools.inspect(data, name)


@router.post("/find")
def find_text(
    file: UploadFile = File(...),
    text: str = Form(..., max_length=200),
    match_case: bool = Form(False),
    user: User = Depends(get_current_user),
) -> dict:
    """Where a text appears, so it can be marked for redaction."""
    [(name, data)] = _read([file])
    return {"matches": pdf_images.find_text(pdf_tools.open_pdf(data, name), text, match_case=match_case)}


@router.post("/text")
def page_text(
    file: UploadFile = File(...),
    page: int = Form(1),
    user: User = Depends(get_current_user),
) -> dict:
    """The lines of text on a page that can be changed, and where they are."""
    [(name, data)] = _read([file])
    lines, scan = pdf_scan.list_lines(pdf_tools.open_pdf(data, name), page)
    return {"lines": lines, "scan": scan}


@router.post("/{tool}")
def run_tool(
    tool: str,
    request: Request,
    files: list[UploadFile] = File(...),
    options: str = Form("{}"),
    image: UploadFile | None = File(None),
    images: list[UploadFile] = File([]),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> Response:
    if tool not in SINGLE and tool not in SPECIAL:
        raise NotFoundError(f"There is no tool called {tool}")
    uploads = _read(files, pdf=tool != "images-to-pdf")
    if tool not in SEVERAL and len(uploads) != 1:
        raise ValidationError("This tool works on one PDF at a time")
    name, data = uploads[0]

    try:
        if tool == "merge":
            parsed = _options(MergeOptions, options)
            result = pdf_tools.merge([pdf_tools.open_pdf(d, n) for n, d in uploads], **parsed.model_dump())
        elif tool == "bates":
            parsed = _options(BatesOptions, options)
            result = pdf_edit.bates([pdf_tools.open_pdf(d, n) for n, d in uploads], **parsed.model_dump())
        elif tool == "images-to-pdf":
            result = pdf_images.from_images(uploads, **_options(FromImagesOptions, options).model_dump())
        elif tool in ("fill-sign", "edit"):
            pictures = [data for _, data in _read(images, pdf=False)]
            source = pdf_tools.open_pdf(data, name)
            if tool == "edit":
                parsed = _options(EditOptions, options)
                changes = [pdf_text.Change(**change.model_dump()) for change in parsed.changes]
                result = pdf_edit.add_items(source, _items(parsed.items), pictures, changes)
            else:
                parsed = _options(FillOptions, options)
                result = pdf_edit.fill_and_sign(source, parsed.values, _items(parsed.items), pictures, lock=parsed.lock)
        elif tool == "unlock":
            result = pdf_tools.unlock(data, _options(UnlockOptions, options).password, name)
        elif tool == "watermark":
            parsed = _options(WatermarkOptions, options)
            picture = image.file.read(10 * 1024 * 1024 + 1) if image else None
            if picture and len(picture) > 10 * 1024 * 1024:
                raise ValidationError("The watermark image must be under 10MB")
            result = pdf_tools.watermark(pdf_tools.open_pdf(data, name), image=picture, **parsed.model_dump())
        else:
            model, run = SINGLE[tool]
            result = run(pdf_tools.open_pdf(data, name), _options(model, options))
    except ValidationError:
        raise
    except Exception as exc:  # noqa: BLE001 -- malformed PDFs fail deep inside pypdf
        pdf_tools.logger.exception("PDF tool %s failed", tool)
        raise ValidationError("This PDF could not be processed. The file may be damaged.") from exc

    # What was done, not to which document or with what text: names and options
    # can carry personal data, and this table is append-only.
    audit.log(
        db,
        audit.PDF_TOOL_USED,
        actor=user,
        details={"tool": tool, "files": len(uploads), "bytes": sum(len(d) for _, d in uploads)},
        ip_address=client_ip(request),
        user_agent=request.headers.get("user-agent"),
        commit=True,
    )

    extension = EXTENSIONS[result.media_type]
    filename = f"{name}{result.suffix}.{extension}"
    headers = {
        "Content-Disposition": f"attachment; filename=\"{tool}.{extension}\"; filename*=UTF-8''{quote(filename)}",
        "X-Page-Count": str(result.page_count),
        "X-Original-Size": str(sum(len(d) for _, d in uploads)),
        "Cache-Control": "no-store",
    }
    if result.notice:
        headers["X-Notice"] = quote(result.notice)
    return Response(result.data, media_type=result.media_type, headers=headers)

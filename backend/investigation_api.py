"""Mount with app.include_router(router); no main import or startup side effects."""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from investigations import MAX_BYTES, RULE_VERSION, InvestigationError, InvestigationStore


router = APIRouter(prefix="/api/investigations", tags=["investigations"])
MAX_MULTIPART_BYTES = MAX_BYTES + 64 * 1024


class CreateInvestigation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)


class EvidenceImport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    format: Literal["json", "jsonl"]


class AnalyzeInvestigation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rule_version: Literal["powershell-encoded-command-v1"] = RULE_VERSION


def get_store():
    return InvestigationStore()


def _call(function, *args):
    try:
        return function(*args)
    except InvestigationError as exc:
        raise HTTPException(exc.status, exc.detail) from None


@router.post("", status_code=201)
def create_investigation(body: CreateInvestigation, store=Depends(get_store)):
    return _call(store.create, body.title, body.description)


@router.get("")
def list_investigations(limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0),
                        store=Depends(get_store)):
    return _call(store.list, limit, offset)


@router.get("/{investigation_id}")
def get_investigation(investigation_id: str, store=Depends(get_store)):
    return _call(store.get, investigation_id)


@router.post("/{investigation_id}/evidence", status_code=201)
async def import_evidence(investigation_id: str, request: Request, store=Depends(get_store)):
    # Bound the entire stream BEFORE multipart parsing/spooling, including when
    # Content-Length is absent or dishonest. File bytes have their own tighter cap.
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "multipart/form-data":
        raise HTTPException(400, "Expected multipart/form-data")
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_MULTIPART_BYTES:
            raise HTTPException(413, "Multipart request exceeds limit")
        chunks.append(chunk)
    body = b"".join(chunks)

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    bounded = Request(request.scope, receive)
    try:
        async with bounded.form(max_files=1, max_fields=1, max_part_size=1024) as form:
            if sorted(key for key, _ in form.multi_items()) != ["file", "format"]:
                raise HTTPException(400, "Expected exactly one file and one format field")
            upload = form["file"]
            if not isinstance(upload, UploadFile):
                raise HTTPException(400, "file must be an uploaded file")
            try:
                options = EvidenceImport(format=form["format"])
            except ValidationError:
                raise HTTPException(400, "Format must be json or jsonl") from None
            raw = await upload.read(MAX_BYTES + 1)
            return await run_in_threadpool(_call, store.import_evidence, investigation_id,
                                          raw, upload.filename or "evidence", options.format)
    except HTTPException:
        raise
    except (ValueError, UnicodeError):
        raise HTTPException(400, "Malformed multipart request") from None


@router.post("/{investigation_id}/analyze")
def analyze_investigation(investigation_id: str, body: AnalyzeInvestigation = AnalyzeInvestigation(),
                          store=Depends(get_store)):
    return _call(store.analyze, investigation_id)


@router.get("/{investigation_id}/report")
def investigation_report(investigation_id: str, store=Depends(get_store)):
    return _call(store.report, investigation_id)


@router.get("/{investigation_id}/export/markdown", response_class=PlainTextResponse)
def investigation_markdown(investigation_id: str, store=Depends(get_store)):
    return PlainTextResponse(_call(store.markdown, investigation_id), media_type="text/markdown",
                             headers={"Content-Disposition": 'attachment; filename="investigation.md"'})

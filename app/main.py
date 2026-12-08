"""The two routes and the page. Nothing is saved to disk or written to a log.

POST /api/parse   one or more PDFs -> linked records, monthly totals and missing documents (JSON)
POST /api/review  those records + the bills the user accepted -> the same as /api/parse, worked out again
POST /api/export  those records (+ optional columns and accepted bills) -> the Excel file, worked out again
GET  /api/columns the All documents columns, for the column picker
GET  /            the page for Hannah
"""
import json
from decimal import Decimal
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from starlette.formparsers import MultiPartException, MultiPartParser

from app.checks import check_record
from app.export import columns_info, preview_row, to_excel, to_json
from app.linker import link
from app.parser import empty_record, parse_file

MAX_FILES_BYTES = 4_000_000         # what the page lets Hannah send (Vercel refuses requests above 4.5 MB)
MAX_BODY_BYTES = 4 * 1024 * 1024    # those files plus the form's own wrapping
TOO_BIG = "These files are more than 4 MB in total. Please upload fewer at a time."
RECORD_KEYS = set(empty_record("x"))
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PAGE = (Path(__file__).parent / "static" / "index.html").read_text(encoding="utf-8")

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/", response_class=HTMLResponse)
def page():
    return PAGE


@app.get("/api/columns")
def columns():
    return columns_info()


@app.post("/api/parse")
async def parse(request: Request):
    body = await read_body(request)
    parser = MultiPartParser(request.headers, one_chunk(body), max_part_size=MAX_BODY_BYTES)
    parser.spool_max_size = MAX_BODY_BYTES   # keep every upload in memory: Starlette spools parts over 1 MB to disk
    try:
        form = await parser.parse()
    except MultiPartException:
        raise HTTPException(400, "The upload couldn't be read. Please try again.")
    uploads = [f for f in form.getlist("files") if hasattr(f, "read")]
    if not uploads:
        raise HTTPException(400, "Please choose at least one PDF.")
    records = []
    for upload in uploads:
        # A folder upload sends "folder/file.pdf"; keep only the file name.
        name = (upload.filename or "upload.pdf").replace("\\", "/").rsplit("/", 1)[-1]
        records.append(check_record(parse_file(name, await upload.read())))
    return Response(to_json(with_preview(link(records))), media_type="application/json")


@app.post("/api/review")
async def review(request: Request):
    """The same records with the user's accepted bills: the same answer as /api/parse, worked out again."""
    records, _, approved = await read_records(request)
    return Response(to_json(with_preview(relink(records, approved))), media_type="application/json")


@app.post("/api/export")
async def export(request: Request):
    records, columns, approved = await read_records(request)
    result = relink(records, approved)
    try:
        xlsx = to_excel(result, columns)
    except ValueError as e:   # an unknown column
        raise HTTPException(400, str(e))
    return Response(xlsx, media_type=XLSX,
                    headers={"Content-Disposition": 'attachment; filename="water-bills.xlsx"'})


async def read_records(request):
    """Records sent back by the page, checked. Returns (records, columns, approved bill numbers)."""
    body = await read_body(request)
    try:
        sent = json.loads(body, parse_float=Decimal)   # money comes back exactly as it was sent
    except ValueError:
        raise HTTPException(400, "The records couldn't be read.")
    if not isinstance(sent, dict):
        raise HTTPException(400, "The records couldn't be read. Please read the bills again.")
    records, columns, approved = sent.get("records"), sent.get("columns"), sent.get("approved", [])
    if not isinstance(records, list) or not all(isinstance(r, dict) and RECORD_KEYS <= set(r) for r in records):
        raise HTTPException(400, "The records couldn't be read. Please read the bills again.")
    if columns is not None and not (isinstance(columns, list) and all(isinstance(c, str) for c in columns)):
        raise HTTPException(400, "The list of columns couldn't be read.")
    if not (isinstance(approved, list) and all(isinstance(n, str) for n in approved)):
        raise HTTPException(400, "The list of accepted bills couldn't be read.")
    return records, columns, approved


def relink(records, approved):
    """Links, approvals and totals, always worked out here. A bill that can't be accepted is refused."""
    try:
        result = link(records, approved)
    except (KeyError, TypeError, ValueError, AttributeError):
        raise HTTPException(400, "The records couldn't be read. Please read the bills again.")
    for number in approved:
        if not any(r["invoiceNumber"] == number and r["approval"]["approved"] for r in result["documents"]):
            raise HTTPException(400, f"Bill {number} can't be added to the total. Only a bill whose page 1 figures "
                                     "add up, and whose only problem is with its charges, VAT or balance, can be accepted.")
    return result


def with_preview(result):
    result["preview"] = preview_row(result)   # the column picker's "first row"
    return result


async def read_body(request):
    """The whole request, refused as soon as it passes the limit (a missing or false length can't get round it)."""
    length = request.headers.get("content-length", "")
    if length.isdigit() and int(length) > MAX_BODY_BYTES:
        raise HTTPException(413, TOO_BIG)
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY_BYTES:
            raise HTTPException(413, TOO_BIG)
    return bytes(body)


async def one_chunk(body):
    yield body

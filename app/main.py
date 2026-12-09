"""The two routes and the page. Nothing is saved to disk or written to a log.

POST /api/parse   one or more PDFs -> linked records, monthly totals and missing documents (JSON)
POST /api/review  those records + the bills the user accepted -> the same as /api/parse, worked out again
POST /api/export  those records (+ optional columns and accepted bills) -> the Excel file, worked out again
POST /api/ai-read one bill we don't recognise + the access code -> a record read by AI (only when the AI keys are set)
GET  /api/columns the All documents columns, for the column picker
GET  /            the page for Hannah
"""
import json

import anthropic
from datetime import date
from decimal import Decimal
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, Response
from starlette.formparsers import MultiPartException, MultiPartParser

from app import ai
from app.checks import check_record
from app.export import columns_info, preview_row, to_excel, to_json
from app.linker import link
from app.parser import empty_record, parse_file

MAX_FILES_BYTES = 4_000_000         # what the page lets Hannah send (Vercel refuses requests above 4.5 MB)
MAX_BODY_BYTES = 4 * 1024 * 1024    # those files plus the form's own wrapping
TOO_BIG = "These files are more than 4 MB in total. Please upload fewer at a time."
AI_SLOW = "The AI took too long to answer. Please try again later, or check this bill by hand."
AI_FAILED = "The AI couldn't read this bill. Please check it by hand."
RECORD_KEYS = set(empty_record("x"))
UNREADABLE = "The records couldn't be read. Please read the bills again."
DATES = ("invoiceDate", "dueDate", "chargeStartDate", "chargeEndDate")
MONEY = ("waterAmount", "wastewaterAmount", "sundryAmount", "netAmount", "vatAmount", "totalAmount", "previousBalance",
         "paymentsReceived", "creditsAndRebills", "balanceBroughtForward", "amountToPay")
LISTS = ("relatedDocuments", "supplyPoints", "meterReadings", "charges", "statementLines", "issues")
COLUMNS = set(columns_info()["order"])
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PAGE = (Path(__file__).parent / "static" / "index.html").read_text(encoding="utf-8")

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/", response_class=HTMLResponse)
def page():
    # The keys are fixed per deployment, so the page only mentions the AI company when the AI can be used.
    return PAGE if ai.enabled() else PAGE.replace(" They are only sent to an outside AI company if you choose to use AI on a bill.", "")


@app.get("/api/columns")
def columns():
    return columns_info()


@app.post("/api/parse")
async def parse(request: Request):
    form = await read_form(request)
    uploads = [f for f in form.getlist("files") if hasattr(f, "read")]
    if not uploads:
        raise HTTPException(400, "Please choose at least one PDF.")
    files = [(file_name(u), await u.read()) for u in uploads]
    return Response(await run_in_threadpool(read_bills, files), media_type="application/json")


def read_bills(files):
    """Runs in the thread pool, so reading PDFs doesn't hold up other requests. Everything here is this request's own."""
    return to_json(with_preview(link([check_record(parse_file(name, data)) for name, data in files])))


@app.post("/api/ai-read")
async def ai_read(request: Request):
    """Hidden unless both keys are set. The access code is checked before anything is read or sent."""
    if not ai.enabled():
        raise HTTPException(404, "Not Found")
    form = await read_form(request)
    upload, code = form.get("file"), form.get("code")
    if not ai.code_ok(code if isinstance(code, str) else ""):
        raise HTTPException(403, "That access code isn't right.")
    if not hasattr(upload, "read"):
        raise HTTPException(400, "Please choose the bill to read.")
    name, data = file_name(upload), await upload.read()
    return Response(await run_in_threadpool(read_with_ai, name, data), media_type="application/json")


def read_with_ai(name, data):
    """Read again here (nothing is stored), so only a bill the parser itself doesn't recognise can be sent."""
    try:
        return to_json(ai.read_with_ai(check_record(parse_file(name, data)), data))
    except ai.NotForAi as e:
        raise HTTPException(400, str(e))
    except anthropic.APITimeoutError:
        raise HTTPException(504, AI_SLOW)
    except (anthropic.APIError, ai.AiFailed):   # never show the API's own error text
        raise HTTPException(502, AI_FAILED)


@app.post("/api/review")
async def review(request: Request):
    """The same records with the user's accepted bills: the same answer as /api/parse, worked out again."""
    records, _, approved = await read_records(request)
    answer = await run_in_threadpool(worked_out, records, approved, lambda result: to_json(with_preview(result)))
    return Response(answer, media_type="application/json")


@app.post("/api/export")
async def export(request: Request):
    records, columns, approved = await read_records(request)
    xlsx = await run_in_threadpool(worked_out, records, approved, lambda result: to_excel(result, columns))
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
        raise HTTPException(400, UNREADABLE)
    if columns is not None and not (isinstance(columns, list) and all(isinstance(c, str) for c in columns)):
        raise HTTPException(400, "The list of columns couldn't be read.")
    unknown = set(columns or ()) - COLUMNS
    if unknown:
        raise HTTPException(400, f"Unknown columns: {', '.join(sorted(unknown))}")
    if not (isinstance(approved, list) and all(isinstance(n, str) for n in approved)):
        raise HTTPException(400, "The list of accepted bills couldn't be read.")
    return records, columns, approved


def worked_out(records, approved, make):
    """The one place records sent back by the page are checked, then linked and turned into the answer by make().
    Links, approvals and totals are always worked out here. A bill that can't be accepted is refused.
    Any record the app can't handle gets the same plain message, never Python's own error text."""
    try:
        if not all(map(readable, records)):
            raise ValueError
        result = link(records, approved)
    except (KeyError, TypeError, ValueError, AttributeError, ArithmeticError):
        raise HTTPException(400, UNREADABLE)
    for number in approved:
        if not any(r["invoiceNumber"] == number and r["approval"]["approved"] for r in result["documents"]):
            if any(r["invoiceNumber"] == number and r["readMethod"] == "ai" for r in result["documents"]):
                raise HTTPException(400, f"Bill {number} read by AI can't be approved. It needs the supplier, document "
                                         "number, type, billing period, net, VAT and total, with net + VAT equal to the "
                                         "total and dates that make sense. It can't be a copy of another bill, and credit "
                                         "notes read by AI can't be approved yet.")
            raise HTTPException(400, f"Bill {number} can't be added to the total. Only a bill whose page 1 figures "
                                     "add up, and whose only problem is with its charges, VAT or balance, can be accepted.")
    try:
        return make(result)
    except (KeyError, TypeError, ValueError, AttributeError, ArithmeticError):
        raise HTTPException(400, UNREADABLE)


def readable(r):
    """The record's own values have the types the app works with. Empty (None) is fine wherever a bill can lack it."""
    return (all(r[k] is None or isinstance(r[k], str) and date.fromisoformat(r[k]) for k in DATES)
            and all(r[k] is None or isinstance(r[k], (Decimal, int)) and not isinstance(r[k], bool) for k in MONEY)
            and all(isinstance(r[k], list) for k in LISTS)
            and isinstance(r["consumption"], dict) and isinstance(r["evidence"], dict))


def with_preview(result):
    result["preview"] = preview_row(result)   # the column picker's "first row"
    result["ai"] = ai.enabled()               # whether the page offers "Try reading this with AI"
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


async def read_form(request):
    body = await read_body(request)
    parser = MultiPartParser(request.headers, one_chunk(body), max_part_size=MAX_BODY_BYTES)
    parser.spool_max_size = MAX_BODY_BYTES   # keep every upload in memory: Starlette spools parts over 1 MB to disk
    try:
        return await parser.parse()
    except MultiPartException:
        raise HTTPException(400, "The upload couldn't be read. Please try again.")


def file_name(upload):
    # A folder upload sends "folder/file.pdf"; keep only the file name.
    return (upload.filename or "upload.pdf").replace("\\", "/").rsplit("/", 1)[-1]


async def one_chunk(body):
    yield body

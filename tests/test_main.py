"""Phase 6: the two routes and the page, called straight through the app (no network, no extra test library)."""
import asyncio
import json
import tempfile
import threading
from decimal import Decimal
from io import BytesIO
from pathlib import Path

import pytest
from openpyxl import load_workbook

from app import main

from app.export import to_json
from app.main import MAX_BODY_BYTES, app
from app.parser import parse_file
from test_parser_rules import make_pdf

DESIGN = Path(__file__).resolve().parent.parent / "bills" / "design"
DESIGN_FILES = sorted(DESIGN.glob("*.pdf"))


def call(method, path, body=b"", content_type=None):
    """Send one request to the app and return (status, headers, body)."""
    return asyncio.run(acall(method, path, body, content_type))


async def acall(method, path, body=b"", content_type=None):
    sent = []
    headers = [(b"content-length", str(len(body)).encode())]
    if content_type:
        headers.append((b"content-type", content_type.encode()))
    messages = [{"type": "http.request", "body": body, "more_body": False}]

    async def receive():
        return messages.pop(0) if messages else {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "method": method, "path": path, "raw_path": path.encode(), "query_string": b"",
             "headers": headers, "http_version": "1.1", "scheme": "http", "server": ("test", 80),
             "client": ("test", 1), "root_path": ""}
    await app(scope, receive, send)
    start = next(m for m in sent if m["type"] == "http.response.start")
    out = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return start["status"], {k.decode(): v.decode() for k, v in start["headers"]}, out


def multipart(files):
    boundary = "----test-boundary"
    body = b""
    for name, data in files:
        body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"files\"; filename=\"{name}\"\r\n"
                 "Content-Type: application/pdf\r\n\r\n").encode() + data + b"\r\n"
    body += f"--{boundary}--\r\n".encode()
    return body, f"multipart/form-data; boundary={boundary}"


def parse(files):
    status, _, body = call("POST", "/api/parse", *multipart(files))
    return status, (json.loads(body, parse_float=Decimal) if status == 200 else json.loads(body))


def design_upload():
    return [(f.name, f.read_bytes()) for f in DESIGN_FILES]


def test_parse_reads_from_memory_the_same_as_from_disk():
    path = DESIGN_FILES[0]
    assert parse_file(path.name, path.read_bytes()) == parse_file(path)


def test_parse_returns_linked_records_monthly_totals_and_missing_documents():
    status, result = parse(design_upload())
    assert status == 200
    assert result["totals"] == {"total": Decimal("9212.63"), "awaitingReview": Decimal("0"), "usage": 2105}
    assert len(result["documents"]) == 10
    feb = [m for m in result["months"] if m["month"] == "February 2025"][0]
    assert (feb["total"], feb["usage"]) == (Decimal("899.92"), 219)
    assert result["missingDocuments"] == []


def test_one_bad_file_does_not_stop_the_others():
    status, result = parse([("notes.pdf", b"This is not a PDF"), design_upload()[0]])
    assert status == 200
    assert [d["reviewStatus"] for d in result["documents"]] == ["rejected", "ok_with_notes"]


def test_folder_paths_keep_only_the_file_name():
    status, result = parse([("bills/2025/" + DESIGN_FILES[0].name, DESIGN_FILES[0].read_bytes())])
    assert result["documents"][0]["sourceFile"] == DESIGN_FILES[0].name


def test_no_files_is_refused_plainly():
    status, result = parse([])
    assert status == 400 and "choose" in result["detail"]


def test_upload_over_the_limit_is_refused():
    status, result = parse([("big.pdf", b"x" * (MAX_BODY_BYTES + 1))])
    assert status == 413 and "4 MB" in result["detail"]


def test_upload_is_never_written_to_disk(monkeypatch):
    def no_disk(*args, **kwargs):
        raise AssertionError("an upload was written to a temporary file")
    monkeypatch.setattr(tempfile, "TemporaryFile", no_disk)
    monkeypatch.setattr(tempfile, "NamedTemporaryFile", no_disk)
    big = DESIGN_FILES[0].read_bytes() + b"\n" * 2_000_000   # over Starlette's usual 1 MB spool
    status, result = parse([("big.pdf", big)])
    assert status == 200


def export(records, columns=None):
    body = json.dumps({"records": records, "columns": columns}).encode()
    return call("POST", "/api/export", body, "application/json")


def test_export_recalculates_links_and_totals_on_the_server():
    _, _, raw = call("POST", "/api/parse", *multipart(design_upload()))
    records = json.loads(raw)["documents"]
    for rec in records:
        rec["ledgerPosition"] = "duplicate"   # whatever the browser sends back, the server links again
    status, headers, body = export(records)
    assert status == 200
    assert headers["content-type"].startswith("application/vnd.openxmlformats-officedocument.spreadsheetml")
    assert "attachment" in headers["content-disposition"]
    ws = load_workbook(BytesIO(body))["Monthly summary"]
    rows = list(ws.iter_rows(values_only=True))
    total = rows[0].index("Total (£)")
    assert sum(Decimal(str(r[total])) for r in rows[1:] if r[total] is not None) == Decimal("9212.63")


def test_export_refuses_unknown_columns_and_bad_records():
    assert export([], ["notAColumn"])[0] == 400
    assert export([{"sourceFile": "x.pdf"}])[0] == 400
    assert call("POST", "/api/export", b"not json", "application/json")[0] == 400
    assert export("not a list")[0] == 400


AI_SENTENCE = "They are only sent to an outside AI company if you choose to use AI on a bill."


def test_page_says_files_are_not_stored_and_inserts_text_safely(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("AI_ACCESS_CODE", raising=False)
    status, headers, body = call("GET", "/")
    page = body.decode()
    assert status == 200 and headers["content-type"].startswith("text/html")
    assert page.count("We don't store your files.") == 2   # the start screen and the results
    assert AI_SENTENCE not in page   # the AI is switched off, so nothing is sent anywhere
    assert "never stored" not in page and "Your files are not stored." not in page
    assert "This sends the bill's text to Anthropic, an outside AI company." in page   # beside the AI button
    assert "Try reading this with AI" in page
    assert "innerHTML" not in page and "insertAdjacentHTML" not in page and "document.write" not in page
    assert "4000000" in page   # the browser checks the 4 MB limit too


# ---------- Phase 6b: accepting a flagged bill ----------
from functools import cache

ALL_FILES = sorted(f for d in ("design", "blind") for f in (DESIGN.parent / d).glob("*.pdf"))


@cache
def all_28_raw():
    status, _, raw = call("POST", "/api/parse", *multipart([(f.name, f.read_bytes()) for f in ALL_FILES]))
    assert status == 200 and len(ALL_FILES) == 28
    return raw


def review(records, approved):
    status, _, body = call("POST", "/api/review", json.dumps({"records": records, "approved": approved}).encode(),
                           "application/json")
    return status, (json.loads(body, parse_float=Decimal) if status == 200 else json.loads(body))


def doc(result, number):
    return next(d for d in result["documents"] if d["invoiceNumber"] == number)


def test_every_document_says_whether_it_can_be_accepted():
    result = json.loads(all_28_raw())
    allowed = sorted(d["invoiceNumber"] for d in result["documents"] if d["approval"]["allowed"])
    assert allowed == ["20010472011", "20010472022"]
    assert all(d["approval"]["approved"] is False for d in result["documents"])


def test_accepting_both_flagged_bills_counts_their_page_1_totals():
    records = json.loads(all_28_raw())["documents"]
    status, result = review(records, ["20010472011", "20010472022"])
    assert status == 200
    assert (result["totals"]["total"], result["totals"]["awaitingReview"]) == (Decimal("30252.10"), Decimal("0"))
    for number, total in (("20010472011", Decimal("1200.53")), ("20010472022", Decimal("1643.33"))):
        d = doc(result, number)
        assert d["approval"] == {"allowed": True, "approved": True}
        assert d["reviewStatus"] == "needs_review" and d["totalAmount"] == total
        assert any(i["type"] == "money" for i in d["issues"])   # its problems stay in the record
    sep = [m for m in result["months"] if m["month"] == "September 2025"][0]
    assert (sep["total"], sep["awaitingReview"], sep["state"]) == (Decimal("1200.53"), None, "Final")
    assert "20010472011 accepted by user" in sep["note"]


def test_accepting_one_moves_only_that_amount_and_leaving_it_out_undoes_it():
    records = json.loads(all_28_raw())["documents"]
    status, one = review(records, ["20010472011"])
    assert (one["totals"]["total"], one["totals"]["awaitingReview"]) == (Decimal("28608.77"), Decimal("1643.33"))
    status, undone = review(json.loads(to_json(one))["documents"], [])   # sent back as the page would
    assert (undone["totals"]["total"], undone["totals"]["awaitingReview"]) == (Decimal("27408.24"), Decimal("2843.86"))
    assert doc(undone, "20010472011")["approval"]["approved"] is False


def test_a_bill_that_does_not_qualify_is_refused():
    records = json.loads(all_28_raw())["documents"]
    for number in ("20010472001", "30000158002", "99999999999"):   # fine already, a credit note, not uploaded
        status, result = review(records, [number])
        assert status == 400 and number in result["detail"]


def test_a_forged_approval_inside_a_record_is_ignored():
    records = json.loads(all_28_raw())["documents"]
    for r in records:
        if r["invoiceNumber"] in ("20010472011", "30000158002"):
            r["approval"] = {"allowed": True, "approved": True}
    status, result = review(records, [])
    assert (result["totals"]["total"], result["totals"]["awaitingReview"]) == (Decimal("27408.24"), Decimal("2843.86"))
    assert doc(result, "20010472011")["approval"] == {"allowed": True, "approved": False}
    assert doc(result, "30000158002")["approval"] == {"allowed": False, "approved": False}


def test_with_none_accepted_nothing_changes():
    records = json.loads(all_28_raw())["documents"]
    status, _, body = call("POST", "/api/review", json.dumps({"records": records, "approved": []}).encode(),
                           "application/json")
    assert status == 200 and json.loads(body) == json.loads(all_28_raw())


def test_review_refuses_a_bad_approved_list():
    assert review([], "20010472011")[0] == 400
    assert review([], [123])[0] == 400


def test_export_shows_the_outcome_of_each_problem():
    records = json.loads(all_28_raw())["documents"]
    body = json.dumps({"records": records, "columns": None, "approved": ["20010472011"]}).encode()
    status, _, xlsx = call("POST", "/api/export", body, "application/json")
    assert status == 200
    wb = load_workbook(BytesIO(xlsx))
    rows = list(wb["Needs review"].iter_rows(values_only=True))
    outcome = {r[0]: r[rows[0].index("Outcome")] for r in rows[1:]}
    assert outcome == {"20010472011": "Accepted by user", "20010472022": "Open"}
    months = list(wb["Monthly summary"].iter_rows(values_only=True))
    total = months[0].index("Total (£)")
    assert sum(Decimal(str(m[total])) for m in months[1:] if m[total] is not None) == Decimal("28608.77")


# ---------- Phase 7b: column picker ----------

def test_columns_lists_locked_columns_groups_and_presets():
    status, headers, body = call("GET", "/api/columns")
    cols = json.loads(body)
    assert status == 200 and headers["content-type"].startswith("application/json")
    assert [c["header"] for c in cols["locked"]] == ["Document number", "Type", "Billing period from",
                                                     "Billing period to", "Review status", "Ledger position", "Total (£)"]
    assert [g["name"] for g in cols["groups"]] == ["Dates and bill details", "Site and account", "Usage", "Costs",
                                                   "Balance and payments", "Other"]
    optional = [c for g in cols["groups"] for c in g["columns"]]
    assert len(cols["locked"]) + len(optional) == 31
    assert sum(c["essentials"] for c in optional) == 8      # 7 locked + 8 = Essentials' 15 columns
    assert sorted(cols["presets"]["Everything"]) == sorted(c["field"] for c in optional)
    assert cols["default"] == "Essentials"


def test_export_adds_locked_columns_back_even_if_the_page_leaves_them_out():
    _, _, raw = call("POST", "/api/parse", *multipart(design_upload()[:1]))
    status, _, xlsx = export(json.loads(raw)["documents"], ["file"])
    assert status == 200
    assert [c.value for c in load_workbook(BytesIO(xlsx))["All documents"][1]] == [
        "Document number", "Type", "Billing period from", "Billing period to", "Review status", "Ledger position",
        "Total (£)", "File name"]


def test_parse_gives_a_preview_of_the_first_spreadsheet_row():
    status, result = parse(design_upload())
    preview = result["preview"]
    assert len(preview) == 31
    assert (preview["number"], preview["periodFrom"], preview["total"], preview["type"]) == \
        ("20010472001", "01/12/2024", "953.65", "Invoice")
    assert preview["file"] == "2025-01-01_20010472001.pdf"


# ---------- Records sent back, and reading off the event loop ----------
UNREADABLE = "The records couldn't be read. Please read the bills again."


@pytest.mark.parametrize("field, value", [
    ("invoiceDate", "bad"), ("dueDate", "bad"), ("chargeStartDate", 5), ("supplyPoints", None),
    ("charges", None), ("consumption", None), ("totalAmount", "953.65"), ("evidence", []),
])
def test_a_record_with_a_value_the_app_cannot_handle_is_refused_plainly(field, value):
    records = json.loads(call("POST", "/api/parse", *multipart(design_upload()[:1]))[2])["documents"]
    records[0][field] = value
    for path in ("/api/review", "/api/export"):
        status, _, body = call("POST", path, json.dumps({"records": records}).encode(), "application/json")
        assert (status, json.loads(body)) == (400, {"detail": UNREADABLE}), path


def test_an_unknown_column_keeps_its_clear_message():
    status, _, body = export([], ["notAColumn"])
    assert (status, json.loads(body)) == (400, {"detail": "Unknown columns: notAColumn"})


def test_a_credit_note_an_unrecognised_bill_and_a_non_pdf_work_through_review_and_download(tmp_path):
    other = make_pdf(tmp_path / "other.pdf", [[(420, 700, "Account Number 1234567")]])
    credit = next(f for f in DESIGN_FILES if "30000158001" in f.name)
    status, result = parse([(credit.name, credit.read_bytes()), ("other.pdf", other.read_bytes()),
                            ("notes.pdf", b"This is not a PDF")])
    assert status == 200
    assert {d["documentType"] for d in result["documents"]} == {"credit_note", "unknown"}
    records = json.loads(to_json(result))["documents"]
    assert review(records, [])[0] == 200
    assert export(records)[0] == 200


def test_reading_pdfs_does_not_stop_other_requests(monkeypatch):
    started, released = threading.Event(), threading.Event()

    def slow_parse(name, data):
        started.set()
        assert released.wait(5), "the page couldn't be served while a PDF was being read"
        return real_parse(name, data)

    real_parse = main.parse_file
    monkeypatch.setattr(main, "parse_file", slow_parse)

    async def both():
        upload = asyncio.create_task(acall("POST", "/api/parse", *multipart(design_upload()[:1])))
        await asyncio.to_thread(started.wait, 5)
        page = await acall("GET", "/")
        released.set()
        return page[0], (await upload)[0]

    assert asyncio.run(both()) == (200, 200)


def test_two_uploads_at_once_keep_their_own_results():
    first = [(f.name, f.read_bytes()) for f in DESIGN_FILES]
    second = [(f.name, f.read_bytes()) for f in ALL_FILES if "blind" in str(f)]
    alone = [json.loads(call("POST", "/api/parse", *multipart(files))[2]) for files in (first, second)]

    async def together():
        return await asyncio.gather(*(acall("POST", "/api/parse", *multipart(files)) for files in (first, second)))

    assert [json.loads(r[2]) for r in asyncio.run(together())] == alone
    assert alone[0]["totals"] != alone[1]["totals"]


# ---------- Phase 8: the AI fallback route (with a fake AI; the real API is never called) ----------
import anthropic
import httpx2

from app import ai
from test_ai import ANSWER, LINES, bill_pdf


def ai_form(name, data, code):
    boundary = "----test-boundary"
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"code\"\r\n\r\n{code}\r\n"
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{name}\"\r\n"
            "Content-Type: application/pdf\r\n\r\n").encode() + data + f"\r\n--{boundary}--\r\n".encode()
    return body, f"multipart/form-data; boundary={boundary}"


@pytest.fixture
def ai_on(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("AI_ACCESS_CODE", "open-sesame-123")
    calls = []
    monkeypatch.setattr(ai, "ask", lambda pages: calls.append(pages) or json.loads(json.dumps(ANSWER)))
    return calls


def ai_read(path, code="open-sesame-123"):
    status, _, body = call("POST", "/api/ai-read", *ai_form(path.name, path.read_bytes(), code))
    return status, json.loads(body, parse_float=Decimal)


def test_without_the_key_or_code_the_ai_feature_is_hidden(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("AI_ACCESS_CODE", "open-sesame-123")
    assert parse(design_upload()[:1])[1]["ai"] is False
    assert ai_read(bill_pdf(tmp_path))[0] == 404


def test_the_ai_reads_an_unrecognised_bill_with_the_right_access_code(tmp_path, ai_on):
    assert parse(design_upload()[:1])[1]["ai"] is True
    status, rec = ai_read(bill_pdf(tmp_path))
    assert status == 200 and len(ai_on) == 1
    assert (rec["readMethod"], rec["totalAmount"], rec["reviewStatus"]) == ("ai", Decimal("120.0"), "needs_review")


def test_a_wrong_access_code_is_refused_without_calling_the_ai(tmp_path, ai_on):
    status, body = ai_read(bill_pdf(tmp_path), code="guess")
    assert status == 403 and body == {"detail": "That access code isn't right."} and ai_on == []


def test_the_ai_is_never_called_for_the_design_bills(ai_on):
    assert parse(design_upload())[0] == 200
    for path in DESIGN_FILES:
        status, body = ai_read(path)
        assert status == 400 and "don't recognise" in body["detail"]
    assert ai_on == []


def test_an_ai_timeout_gives_a_plain_message(tmp_path, ai_on, monkeypatch):
    def slow(pages):
        raise anthropic.APITimeoutError(request=httpx2.Request("POST", "https://api.anthropic.com"))
    monkeypatch.setattr(ai, "ask", slow)
    assert ai_read(bill_pdf(tmp_path)) == (504, {"detail": "The AI took too long to answer. Please try again later, "
                                                            "or check this bill by hand."})


def test_an_ai_bill_counts_only_once_approved_on_review_and_export(tmp_path, ai_on):
    _, rec = ai_read(bill_pdf(tmp_path))
    records = [json.loads(to_json(rec))]
    assert review(records, [])[1]["totals"]["total"] == Decimal("0")
    status, result = review(records, ["INV-1001"])
    assert status == 200 and result["totals"]["total"] == Decimal("120.0")
    status, _, xlsx = call("POST", "/api/export", json.dumps({"records": records, "approved": ["INV-1001"]}).encode(),
                           "application/json")
    assert status == 200
    ws = load_workbook(BytesIO(xlsx))["Needs review"]
    assert "Accepted by user" in [c.value for row in ws.iter_rows() for c in row]


def test_an_ai_bill_that_fails_a_rule_is_refused_with_a_plain_reason(tmp_path, ai_on, monkeypatch):
    monkeypatch.setattr(ai, "ask", lambda pages: dict(json.loads(json.dumps(ANSWER)), supplier={"value": None, "page": None, "quote": None}))
    _, rec = ai_read(bill_pdf(tmp_path))
    status, body = review([json.loads(to_json(rec))], ["INV-1001"])
    assert status == 400 and "INV-1001" in body["detail"] and "supplier" in body["detail"]


def test_page_mentions_the_outside_ai_company_only_when_the_ai_is_on(ai_on):
    page = call("GET", "/")[2].decode()
    assert page.count("We don't store your files.") == 2 and page.count(AI_SENTENCE) == 2

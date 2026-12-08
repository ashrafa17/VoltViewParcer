"""Phase 6: the two routes and the page, called straight through the app (no network, no extra test library)."""
import asyncio
import json
import tempfile
from decimal import Decimal
from io import BytesIO
from pathlib import Path

from openpyxl import load_workbook

from app.export import to_json
from app.main import MAX_BODY_BYTES, app
from app.parser import parse_file

DESIGN = Path(__file__).resolve().parent.parent / "bills" / "design"
DESIGN_FILES = sorted(DESIGN.glob("*.pdf"))


def call(method, path, body=b"", content_type=None):
    """Send one request to the app and return (status, headers, body)."""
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
    asyncio.run(app(scope, receive, send))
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


def test_page_says_files_are_not_stored_and_inserts_text_safely():
    status, headers, body = call("GET", "/")
    page = body.decode()
    assert status == 200 and headers["content-type"].startswith("text/html")
    assert "Your files are not stored." in page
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

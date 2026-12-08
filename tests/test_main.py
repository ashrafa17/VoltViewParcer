"""Phase 6: the two routes and the page, called straight through the app (no network, no extra test library)."""
import asyncio
import json
import tempfile
from decimal import Decimal
from io import BytesIO
from pathlib import Path

from openpyxl import load_workbook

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

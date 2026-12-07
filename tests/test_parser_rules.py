"""Phase 2 rules: bad files, scans, unknown layouts, conflicts and unrecognised lines."""
import re
from decimal import Decimal
from pathlib import Path

import pdfplumber
import pytest
from pdfminer.pdfdocument import PDFPasswordIncorrect
from pdfplumber.utils.exceptions import PdfminerException

from app import parser
from app.parser import parse_file

DESIGN = Path(__file__).resolve().parent.parent / "bills" / "design"


def make_pdf(path, pages):
    """Write a tiny PDF by hand. pages = list of [(x, y, text), ...]; an empty list is a page with no text."""
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", None,
               "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for items in pages:
        stream = "".join(f"BT /F1 10 Tf {x} {y} Td ({t}) Tj ET\n" for x, y, t in items)
        objects.append(f"<< /Length {len(stream)} >>\nstream\n{stream}endstream")
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                       f"/Resources << /Font << /F1 3 0 R >> >> /Contents {len(objects)} 0 R >>")
        kids.append(f"{len(objects)} 0 R")
    objects[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    out, offsets = "%PDF-1.4\n", []
    for n, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{n} 0 obj\n{body}\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n"
    out += "".join(f"{o:010d} 00000 n \n" for o in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n"
    path.write_bytes(out.encode("latin-1"))
    return path


def issue_types(rec):
    return [i["type"] for i in rec["issues"]]


def test_text_file_renamed_as_pdf_is_rejected(tmp_path):
    fake = tmp_path / "bill.pdf"
    fake.write_text("This is not a PDF")
    rec = parse_file(fake)
    assert rec["reviewStatus"] == "rejected"
    assert "could not be opened as a PDF" in rec["issues"][0]["description"]
    assert rec["totalAmount"] is None


def test_password_protected_file_is_rejected(tmp_path, monkeypatch):
    # pdfplumber wraps pdfminer's password error like this.
    def locked(_path):
        raise PdfminerException(PDFPasswordIncorrect())
    monkeypatch.setattr(pdfplumber, "open", locked)
    rec = parse_file(tmp_path / "locked.pdf")
    assert rec["reviewStatus"] == "rejected"
    assert "password-protected" in rec["issues"][0]["description"]


def test_one_bad_file_does_not_stop_the_others(tmp_path):
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"%PDF-1.4 broken")
    good = next(DESIGN.glob("*_20010472001.pdf"))
    results = [parse_file(p) for p in (bad, good)]
    assert [r["reviewStatus"] for r in results] == ["rejected", "ok"]


def test_page_with_no_text_is_flagged_as_a_scan(tmp_path):
    rec = parse_file(make_pdf(tmp_path / "scan.pdf", [[]]))
    assert "scan" in issue_types(rec)
    assert rec["reviewStatus"] == "needs_review"


def test_unknown_layout_keeps_labels_as_suggestions_only(tmp_path):
    # x=420 of 612 puts the label in the right-hand column, where account numbers are read.
    pdf = make_pdf(tmp_path / "other.pdf", [[(420, 700, "Account Number 1234567")]])
    rec = parse_file(pdf)
    assert rec["documentType"] == "unknown"
    assert rec["layout"] is None
    assert rec["supplierAccountNumber"] is None
    assert rec["evidence"]["supplierAccountNumber"] == {
        "page": 1, "text": "Account Number 1234567", "value": "1234567", "suggested": True}
    assert "unknownLayout" in issue_types(rec)
    assert rec["reviewStatus"] == "needs_review"


def test_label_with_two_different_values_is_a_conflict_and_left_empty():
    rec = parser.empty_record("x.pdf")
    text = "Total Charges £10.00\nTotal Charges £12.00"
    value = parser.pick(rec, "totalAmount", text, 1, r"^Total Charges £?([\d,]+\.\d{2})$")
    assert value is None
    assert issue_types(rec) == ["conflict"]


def test_label_repeated_with_the_same_value_is_fine():
    rec = parser.empty_record("x.pdf")
    text = "Total Charges £10.00\nTotal Charges £10.00"
    value = parser.pick(rec, "totalAmount", text, 1, r"^Total Charges £?([\d,]+\.\d{2})$",
                        lambda m: parser.to_money(m.group(1)))
    assert value == Decimal("10.00") and rec["issues"] == []


PAGE4 = """Your readings
980764231 14857 E 01/02/2025 15029 V 23/02/2025 172
{read_extra}
Your charges
Volumetric Unit Number Charge (£) VAT VAT (£) TOTAL (£)
Metered Foul Sewerage (R) 1.692500 163.4 M3 276.55 Z 0.00 276.55
Volumetric
{charge_extra}
Bill totals
276.55 0.00 276.55
Account 7042861 | Bill 20010472004"""


def read_page4(read_extra="", charge_extra=""):
    rec = parser.empty_record("x.pdf")
    parser.read_page4(rec, PAGE4.format(read_extra=read_extra, charge_extra=charge_extra), 4, credit=False)
    return rec


def test_clean_page4_raises_no_issues():
    rec = read_page4()
    assert rec["issues"] == []
    assert rec["charges"][0]["description"] == "Metered Foul Sewerage Volumetric"


def test_unrecognised_charge_line_raises_an_issue():
    rec = read_page4(charge_extra="Trade Effluent Charge 12.50 per load 3 37.50")
    assert issue_types(rec) == ["unrecognisedLine"]


def test_unrecognised_read_line_raises_an_issue():
    rec = read_page4(read_extra="980764231 15029 V 23/02/2025 ? 01/03/2025 47")
    assert issue_types(rec) == ["unrecognisedLine"]


def test_new_charge_type_in_the_known_format_is_kept_and_flagged():
    rec = read_page4(charge_extra="Surface Drainage (R) 0.500000 28 DAYS 14.00 Z 0.00 14.00")
    assert issue_types(rec) == ["unknownChargeType"]
    assert rec["charges"][-1]["netAmount"] == Decimal("14.00")


def test_credit_note_lines_on_page4_become_negative():
    rec = parser.empty_record("x.pdf")
    parser.read_page4(rec, PAGE4.format(read_extra="", charge_extra=""), 4, credit=True)
    assert rec["charges"][0]["netAmount"] == Decimal("-276.55")
    assert rec["meterReadings"][0]["consumption"] == -172
    assert rec["meterReadings"][0]["startReading"] == 14857


# ---------- review fixes ----------

def test_malformed_number_in_a_charge_line_is_flagged_not_a_crash():
    rec = read_page4(charge_extra="Potable Water Volumetric (R) 2.472.200 47 M3 116.19 Z 0.00 116.19")
    assert issue_types(rec) == ["unrecognisedLine"]
    assert len(rec["charges"]) == 1   # only the good line; the bad one is not guessed


def test_malformed_return_to_sewer_is_flagged_not_a_crash():
    rec = parser.empty_record("x.pdf")
    meters, _ = parser.read_page4(rec, "Your meter information\n980764231 15 219 95.0.0", 4, credit=False)
    assert meters == [] and issue_types(rec) == ["unrecognisedLine"]


def test_unexpected_error_rejects_only_that_file(monkeypatch):
    real_read_record = parser.read_record

    def explode_on_001(rec, pages):
        if rec["sourceFile"].endswith("20010472001.pdf"):
            raise RuntimeError("boom")
        real_read_record(rec, pages)

    monkeypatch.setattr(parser, "read_record", explode_on_001)
    paths = [next(DESIGN.glob(f"*_{n}.pdf")) for n in ("20010472001", "20010472002")]
    bad, good = [parse_file(p) for p in paths]
    assert bad["reviewStatus"] == "rejected" and bad["totalAmount"] is None
    assert good["totalAmount"] == Decimal("1006.69")


def test_rejected_file_has_no_layout(tmp_path):
    fake = tmp_path / "bill.pdf"
    fake.write_text("This is not a PDF")
    assert parse_file(fake)["layout"] is None


def test_scanned_page_is_not_called_text_layer(tmp_path):
    rec = parse_file(make_pdf(tmp_path / "scan.pdf", [[(420, 700, "Account Number 1234567")], []]))
    assert rec["readMethod"] != "text_layer"


@pytest.mark.parametrize("amount,ok", [
    ("1,152.89", True), ("1152.89", True), ("0.00", True), ("12,345,678.90", True),
    ("1,15,2.89", False), (",,5.00", False), ("1,1152.89", False), ("1152.8", False)])
def test_money_must_be_correctly_grouped(amount, ok):
    assert bool(re.fullmatch(parser.MONEY, amount)) == ok

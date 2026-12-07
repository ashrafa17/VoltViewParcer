"""Phase 3: checks on one document, tested with broken copies of real bills.

Text changes are made to the text pdfplumber reads from a real bill (the same as if the PDF said it).
Page changes (remove, shuffle) are made to real PDF files with pypdfium2, which pdfplumber already installs.
"""
from decimal import Decimal
from pathlib import Path

import pypdfium2 as pdfium
import pytest

from app import parser
from app.checks import check_record
from app.parser import parse_file
from tests.test_parser_rules import make_pdf

DESIGN = Path(__file__).resolve().parent.parent / "bills" / "design"


def bill(number):
    return next(DESIGN.glob(f"*_{number}.pdf"))


def read_with_edits(monkeypatch, path, edits):
    """Parse and check a real bill after replacing text on given pages. Each edit must find its text."""
    real_read_page = parser.read_page
    used = set()

    def edited(page, number):
        text = real_read_page(page, number)
        for i, (on_page, old, new) in enumerate(edits):
            if on_page == number:
                for part in ("full", "left", "right", "main"):
                    if old in text[part]:
                        text[part] = text[part].replace(old, new)
                        used.add(i)
        return text

    monkeypatch.setattr(parser, "read_page", edited)
    rec = check_record(parse_file(path))
    assert used == set(range(len(edits))), "an edit didn't find its text, so the test would prove nothing"
    return rec


def with_pages(tmp_path, number, order):
    src = pdfium.PdfDocument(bill(number))
    new = pdfium.PdfDocument.new()
    new.import_pages(src, order)
    out = tmp_path / f"{number}_pages.pdf"
    new.save(out)
    return check_record(parse_file(out))


def review_types(rec):
    return {i["type"] for i in rec["issues"] if i["severity"] in ("review", "reject")}


# Each broken copy: (name, how to make it, an issue type it must raise)
BROKEN = {
    "total changed": (
        "20010472001", [(1, "Total Charges £953.65", "Total Charges £963.65")], "money"),
    "charge changed": (
        "20010472001", [(4, "150 M3 370.83 Z 0.00 370.83", "150 M3 380.83 Z 0.00 380.83")], "money"),
    "reading changed": (
        "20010472001", [(4, "14530 V 21/12/2024 150", "14540 V 21/12/2024 150")], "reads"),
    "VAT code changed": (
        "20010472001", [(4, "150 M3 370.83 Z 0.00", "150 M3 370.83 S 0.00")], "vat"),
    "label changed": (
        "20010472001", [(1, "Total Charges £953.65", "Total Charged £953.65")], "missingAmount"),
    "date changed": (
        "20010472001", [(1, "01 December 2024 - 31 December 2024", "01 December 2024 - 30 December 2024")], "period"),
    "CR removed from credit note": (
        "30000158001", [(1, " CR", "")], "sign"),
}


@pytest.mark.parametrize("name", BROKEN)
def test_broken_copy_is_flagged(monkeypatch, name):
    number, edits, must_raise = BROKEN[name]
    rec = read_with_edits(monkeypatch, bill(number), edits)
    assert rec["reviewStatus"] == "needs_review"
    assert must_raise in review_types(rec)


def test_page_4_removed_is_flagged(tmp_path):
    rec = with_pages(tmp_path, "20010472001", [0, 1, 2])
    assert rec["reviewStatus"] == "needs_review"
    assert any(i["description"] == "Page 4 of 4 is missing or has no page number." for i in rec["issues"])


def test_shuffled_pages_are_flagged(tmp_path):
    rec = with_pages(tmp_path, "20010472001", [2, 0, 1, 3])
    assert rec["reviewStatus"] == "needs_review"
    assert any("out of order" in i["description"] for i in rec["issues"])


def test_page_from_another_bill_is_flagged(tmp_path):
    a, b = pdfium.PdfDocument(bill("20010472001")), pdfium.PdfDocument(bill("20010472002"))
    new = pdfium.PdfDocument.new()
    new.import_pages(a, [0, 1, 2])
    new.import_pages(b, [3])
    out = tmp_path / "mixed.pdf"
    new.save(out)
    rec = check_record(parse_file(out))
    assert rec["reviewStatus"] == "needs_review"
    assert any("more than one document" in i["description"] for i in rec["issues"])


def test_made_up_supplier_layout_is_flagged(tmp_path):
    pdf = make_pdf(tmp_path / "acme.pdf", [[(40, 750, "ACME WATER LTD"), (40, 700, "Total Charges 120.00"),
                                            (420, 700, "Account Number 5550001")]])
    rec = check_record(parse_file(pdf))
    assert rec["reviewStatus"] == "needs_review"
    assert "unknownLayout" in review_types(rec)


def test_text_file_renamed_as_pdf_is_rejected(tmp_path):
    fake = tmp_path / "bill.pdf"
    fake.write_text("Total Charges £953.65")
    assert check_record(parse_file(fake))["reviewStatus"] == "rejected"


def test_valid_bill_with_unpaid_balance_passes(monkeypatch):
    # 002 as if 001 (£953.65) had not been paid: it is carried forward and added to "Please pay".
    rec = read_with_edits(monkeypatch, bill("20010472002"), [
        (1, "Payments received £953.65 CR", "Payments received £0.00"),
        (1, "Balance brought forward £0.00", "Balance brought forward £953.65"),
        (1, "Please pay £1,006.69", "Please pay £1,960.34"),
    ])
    assert review_types(rec) == set()
    assert rec["reviewStatus"] == "ok_with_notes"


def test_unpaid_balance_that_does_not_add_up_is_flagged(monkeypatch):
    rec = read_with_edits(monkeypatch, bill("20010472002"), [
        (1, "Payments received £953.65 CR", "Payments received £0.00"),
        (1, "Please pay £1,006.69", "Please pay £1,960.34"),
    ])
    assert "balance" in review_types(rec)


EXPECTED_REVIEW = {"20010472003": {"oddEstimate"}, "30000158001": {"oddEstimate"}}


@pytest.mark.parametrize("path", sorted(DESIGN.glob("*.pdf")), ids=lambda p: p.stem)
def test_real_bills_pass_every_check(path):
    """Only 003 and its credit note go to review: their estimate gives 18.2 m³ a day against 7.8."""
    rec = check_record(parse_file(path))
    number = rec["invoiceNumber"]
    assert review_types(rec) == EXPECTED_REVIEW.get(number, set())
    assert "estimatedRead" in {i["type"] for i in rec["issues"]}   # all 10 have an estimated read


# ---------- review fixes ----------

def test_badly_grouped_amount_is_left_empty_and_flagged(monkeypatch):
    rec = read_with_edits(monkeypatch, bill("20010472001"), [(1, "Total Charges £953.65", "Total Charges £9,53.65")])
    assert rec["totalAmount"] is None
    assert rec["reviewStatus"] == "needs_review"
    assert any("Total Charges £9,53.65" in str(i["actual"]) for i in rec["issues"])


def test_unexpected_error_in_a_check_flags_only_that_document(monkeypatch):
    from app import checks

    def explode(rec):
        raise RuntimeError("boom")

    monkeypatch.setattr(checks, "check_lines", explode)
    rec = check_record(parse_file(bill("20010472001")))
    assert rec["reviewStatus"] == "needs_review"
    assert "checkFailed" in review_types(rec)



# The text layer can drop the space between a label and its value ("Bill Date / Tax Point01 September 2025").
JOINED = [
    ("Bill Date / Tax Point", "invoiceDate", "2025-01-01"),
    ("Account Number", "supplierAccountNumber", "7042861"),
    ("Bill number", "invoiceNumber", "20010472001"),
    ("For the period", "chargeStartDate", "2024-12-01"),
    ("Total Charges", "totalAmount", Decimal("953.65")),
    ("Please pay", "amountToPay", Decimal("953.65")),
]


@pytest.mark.parametrize("label, field, value", JOINED, ids=[j[1] for j in JOINED])
def test_label_joined_to_its_value_is_still_read(monkeypatch, label, field, value):
    rec = read_with_edits(monkeypatch, bill("20010472001"), [(1, f"{label} ", label)])
    assert rec[field] == value
    assert review_types(rec) == set()


def test_page_1_and_page_4_mismatch_is_said_plainly(monkeypatch):
    rec = read_with_edits(monkeypatch, bill("20010472001"), [(1, "Total Charges £953.65", "Total Charges £963.65")])
    assert any("page 1 says £963.65 but page 4 says £953.65" in i["description"] for i in rec["issues"])


def test_missing_bill_date_is_its_own_kind_of_issue(monkeypatch):
    rec = read_with_edits(monkeypatch, bill("20010472001"),
                          [(1, "Bill Date / Tax Point 01 January 2025", "Bill Date / Tax Point")])
    assert rec["invoiceDate"] is None
    assert "missingDate" in review_types(rec) and "missingValue" not in review_types(rec)

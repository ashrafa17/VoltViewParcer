"""The AI fallback, with a fake AI answer. The real API is never called in tests."""
import copy
from decimal import Decimal
from pathlib import Path

import pytest

from app import ai
from app.linker import link
from app.parser import parse_file
from test_parser_rules import make_pdf

LINES = ["Acme Water Ltd", "Invoice INV-1001", "Account number 556677", "Issue date 05/04/2025",
         "Billing period 01/03/2025 to 31/03/2025", "Water used 12 m3", "Net 100.00", "VAT 20.00", "Total 120.00"]


def bill_pdf(tmp_path, lines=LINES, name="acme.pdf"):
    return make_pdf(tmp_path / name, [[(72, 740 - 20 * i, line) for i, line in enumerate(lines)]])


def found(value, quote, page=1):
    return {"value": value, "page": page, "quote": quote}


ANSWER = {
    "supplier": found("Acme Water Ltd", "Acme Water Ltd"),
    "accountNumber": found("556677", "Account number 556677"),
    "documentType": found("invoice", "Invoice INV-1001"),
    "documentNumber": found("INV-1001", "Invoice INV-1001"),
    "issueDate": found("05/04/2025", "Issue date 05/04/2025"),
    "periodFrom": found("01/03/2025", "Billing period 01/03/2025 to 31/03/2025"),
    "periodTo": found("31/03/2025", "Billing period 01/03/2025 to 31/03/2025"),
    "usage": found("12", "Water used 12 m3"),
    "unit": found("m3", "Water used 12 m3"),
    "net": found("100.00", "Net 100.00"),
    "vat": found("20.00", "VAT 20.00"),
    "total": found("120.00", "Total 120.00"),
}


def read(tmp_path, monkeypatch, answer=ANSWER, lines=LINES):
    monkeypatch.setattr(ai, "ask", lambda pages: copy.deepcopy(answer))
    path = bill_pdf(tmp_path, lines)
    return ai.read_with_ai(parse_file(path), path.read_bytes())


def test_correct_values_are_kept_with_their_quotes_and_need_review(tmp_path, monkeypatch):
    rec = read(tmp_path, monkeypatch)
    assert (rec["readMethod"], rec["reviewStatus"], rec["documentType"]) == ("ai", "needs_review", "invoice")
    assert (rec["supplierName"], rec["supplierAccountNumber"], rec["invoiceNumber"]) == ("Acme Water Ltd", "556677", "INV-1001")
    assert (rec["invoiceDate"], rec["chargeStartDate"], rec["chargeEndDate"]) == ("2025-04-05", "2025-03-01", "2025-03-31")
    assert (rec["netAmount"], rec["vatAmount"], rec["totalAmount"]) == (Decimal("100.00"), Decimal("20.00"), Decimal("120.00"))
    assert rec["consumption"] == {"total": 12, "unit": "m3", "hasEstimate": None}
    assert rec["evidence"]["totalAmount"] == {"page": 1, "text": "Total 120.00", "value": "120.00"}
    assert [i["type"] for i in rec["issues"]] == ["readByAi"]


def test_an_invented_quote_or_a_value_not_in_its_quote_is_left_empty(tmp_path, monkeypatch):
    answer = dict(ANSWER, total=found("120.00", "Total due 120.00"),          # not on the page
                  net=found("100.00", "VAT 20.00"),                            # on the page, but not this value
                  vat=found("20.00", "VAT 20.00", page=2))                     # no page 2
    rec = read(tmp_path, monkeypatch, answer)
    assert (rec["netAmount"], rec["vatAmount"], rec["totalAmount"]) == (None, None, None)
    assert "total" in next(i["description"] for i in rec["issues"] if i["type"] == "aiValueNotFound")


def test_a_badly_formed_amount_or_date_is_never_guessed(tmp_path, monkeypatch):
    lines = LINES[:3] + ["Issue date 04/31/2025"] + LINES[4:7] + ["VAT 2,00.00", "Total 120.00"]
    answer = dict(ANSWER, issueDate=found("04/31/2025", "Issue date 04/31/2025"), vat=found("2,00.00", "VAT 2,00.00"))
    rec = read(tmp_path, monkeypatch, answer, lines)
    assert (rec["invoiceDate"], rec["vatAmount"]) == (None, None)


def test_a_missing_field_is_empty_and_an_answer_of_the_wrong_shape_is_ignored(tmp_path, monkeypatch):
    rec = read(tmp_path, monkeypatch, dict(ANSWER, supplier=found(None, None), net="100.00"))
    assert (rec["supplierName"], rec["netAmount"]) == (None, None)
    assert read(tmp_path, monkeypatch, "not a dict")["totalAmount"] is None


def test_a_credit_note_is_flagged_as_not_approvable(tmp_path, monkeypatch):
    lines = ["Acme Water Ltd", "Credit note CN-7"] + LINES[2:]
    answer = dict(ANSWER, documentType=found("credit_note", "Credit note CN-7"), documentNumber=found("CN-7", "Credit note CN-7"))
    rec = read(tmp_path, monkeypatch, answer, lines)
    assert rec["documentType"] == "credit_note"
    assert "aiCreditNote" in [i["type"] for i in rec["issues"]]


def test_only_an_unrecognised_bill_with_text_can_be_read_and_never_a_design_bill(tmp_path, monkeypatch):
    def no_ai(pages):
        raise AssertionError("the AI was called")
    monkeypatch.setattr(ai, "ask", no_ai)
    design = sorted((Path(__file__).resolve().parent.parent / "bills" / "design").glob("*.pdf"))
    assert len(design) == 10
    for path in design:
        with pytest.raises(ai.NotForAi):
            ai.read_with_ai(parse_file(path), path.read_bytes())
    blank = make_pdf(tmp_path / "scan.pdf", [[]])
    with pytest.raises(ai.NotForAi):
        ai.read_with_ai(parse_file(blank), blank.read_bytes())


def test_more_than_ten_pages_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(ai, "ask", lambda pages: pytest.fail("the AI was called"))
    path = make_pdf(tmp_path / "long.pdf", [[(72, 700, f"Acme page {n}")] for n in range(11)])
    with pytest.raises(ai.NotForAi):
        ai.read_with_ai(parse_file(path), path.read_bytes())


def test_the_feature_needs_both_the_key_and_the_access_code(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("AI_ACCESS_CODE", "open-sesame-123")
    assert not ai.enabled()
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    assert ai.enabled()
    assert ai.code_ok("open-sesame-123") and not ai.code_ok("wrong") and not ai.code_ok("")


# ---------- Approval, totals and the spreadsheet ----------
from io import BytesIO

from openpyxl import load_workbook

from app.checks import check_record
from app.export import to_excel

DESIGN = Path(__file__).resolve().parent.parent / "bills" / "design"


def ai_record(tmp_path, monkeypatch, answer=ANSWER, lines=LINES):
    return read(tmp_path, monkeypatch, answer, lines)


def test_an_unapproved_ai_bill_counts_in_no_total_and_an_approved_one_does(tmp_path, monkeypatch):
    rec = ai_record(tmp_path, monkeypatch)
    before = link([copy.deepcopy(rec)])
    assert before["totals"] == {"total": Decimal("0"), "awaitingReview": Decimal("0"), "usage": 0}
    assert before["documents"][0]["approval"] == {"allowed": True, "approved": False}
    assert "read by AI, not approved" in before["months"][0]["note"]
    after = link([copy.deepcopy(rec)], ["INV-1001"])
    assert after["totals"] == {"total": Decimal("120.00"), "awaitingReview": Decimal("0"), "usage": 12}
    month = after["months"][0]
    assert (month["net"], month["vat"], month["total"], month["usage"]) == (Decimal("100.00"), Decimal("20.00"), Decimal("120.00"), 12)
    assert "read by AI, approved by user" in month["note"]


@pytest.mark.parametrize("change", [
    {"total": found("125.00", "Total 125.00")},       # net + VAT isn't the total
    {"supplier": found(None, None)},                  # a required field is missing
    {"periodFrom": found("31/03/2025", "Billing period 01/03/2025 to 31/03/2025"),
     "periodTo": found("01/03/2025", "Billing period 01/03/2025 to 31/03/2025")},   # period runs backwards
])
def test_an_ai_bill_that_fails_a_rule_cannot_be_approved(tmp_path, monkeypatch, change):
    lines = LINES[:-1] + ["Total 125.00"] if "total" in change else LINES
    rec = ai_record(tmp_path, monkeypatch, dict(ANSWER, **change), lines)
    result = link([rec], ["INV-1001"])
    assert result["documents"][0]["approval"] == {"allowed": False, "approved": False}
    assert result["totals"]["total"] == Decimal("0")


def test_an_ai_credit_note_cannot_be_approved(tmp_path, monkeypatch):
    lines = ["Acme Water Ltd", "Credit note CN-7"] + LINES[2:]
    answer = dict(ANSWER, documentType=found("credit_note", "Credit note CN-7"), documentNumber=found("CN-7", "Credit note CN-7"))
    result = link([ai_record(tmp_path, monkeypatch, answer, lines)], ["CN-7"])
    assert result["documents"][0]["approval"]["allowed"] is False


def test_a_duplicate_ai_bill_cannot_be_approved_twice(tmp_path, monkeypatch):
    rec = ai_record(tmp_path, monkeypatch)
    result = link([copy.deepcopy(rec), dict(copy.deepcopy(rec), sourceFile="copy.pdf")], ["INV-1001"])
    assert [d["approval"]["allowed"] for d in result["documents"]] == [True, False]
    assert result["totals"]["total"] == Decimal("120.00")


def test_usage_in_another_unit_is_left_out_and_the_note_says_so(tmp_path, monkeypatch):
    lines = LINES[:5] + ["Water used 12 kl"] + LINES[6:]
    answer = dict(ANSWER, usage=found("12", "Water used 12 kl"), unit=found("kl", "Water used 12 kl"))
    result = link([ai_record(tmp_path, monkeypatch, answer, lines)], ["INV-1001"])
    assert (result["totals"]["total"], result["totals"]["usage"]) == (Decimal("120.00"), 0)
    assert "usage left out: the unit is kl, not m³" in result["months"][0]["note"]


def test_gaps_and_reads_are_only_compared_for_the_same_supplier_and_account():
    first, third = (check_record(parse_file(p)) for p in sorted(DESIGN.glob("*.pdf"))[0:3:2])
    assert "gap" in [i["type"] for i in link([copy.deepcopy(first), copy.deepcopy(third)])["documents"][1]["issues"]]
    third["supplierName"] = "Another Water Co"
    assert "gap" not in [i["type"] for d in link([first, third])["documents"] for i in d["issues"]]


def test_the_spreadsheet_says_whether_an_ai_bill_was_approved(tmp_path, monkeypatch):
    rec = ai_record(tmp_path, monkeypatch)
    for approved, label in (([], "Read by AI, not approved"), (["INV-1001"], "Read by AI, approved by user")):
        ws = load_workbook(BytesIO(to_excel(link([copy.deepcopy(rec)], approved), ["readMethod"])))["All documents"]
        header = [c.value for c in ws[1]]
        assert ws[2][header.index("Read method")].value == label


# ---------- AI number clashes, long decimals, short codes and notes ----------

def test_an_ai_bill_with_the_same_number_as_a_real_bill_never_knocks_the_real_one_out(tmp_path, monkeypatch):
    real = check_record(parse_file(sorted(DESIGN.glob("*.pdf"))[0]))
    lines = ["Acme Water Ltd", f"Invoice {real['invoiceNumber']}"] + LINES[2:]
    answer = dict(ANSWER, documentType=found("invoice", f"Invoice {real['invoiceNumber']}"),
                  documentNumber=found(real["invoiceNumber"], f"Invoice {real['invoiceNumber']}"))
    result = link([real, ai_record(tmp_path, monkeypatch, answer, lines)])
    assert [d["ledgerPosition"] for d in result["documents"]] == ["current", "current"]
    assert result["totals"]["total"] == real["totalAmount"]


def test_usage_with_more_than_three_decimals_is_left_empty(tmp_path, monkeypatch):
    lines = LINES[:5] + ["Water used 12.123456789012345678 m3"] + LINES[6:]
    answer = dict(ANSWER, usage=found("12.123456789012345678", "Water used 12.123456789012345678 m3"),
                  unit=found("m3", "Water used 12.123456789012345678 m3"))
    assert read(tmp_path, monkeypatch, answer, lines)["consumption"]["total"] is None
    lines = LINES[:5] + ["Water used 12.125 m3"] + LINES[6:]
    answer = dict(ANSWER, usage=found("12.125", "Water used 12.125 m3"), unit=found("m3", "Water used 12.125 m3"))
    assert read(tmp_path, monkeypatch, answer, lines)["consumption"]["total"] == Decimal("12.125")


def test_a_short_access_code_keeps_the_feature_hidden(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("AI_ACCESS_CODE", "hannah")
    assert not ai.enabled() and not ai.code_ok("hannah")
    monkeypatch.setenv("AI_ACCESS_CODE", "twelve-chars")
    assert ai.enabled() and ai.code_ok("twelve-chars")


def test_an_approved_ai_bill_with_usage_in_another_unit_still_says_it_was_approved(tmp_path, monkeypatch):
    lines = LINES[:5] + ["Water used 12 kl"] + LINES[6:]
    answer = dict(ANSWER, usage=found("12", "Water used 12 kl"), unit=found("kl", "Water used 12 kl"))
    note = link([ai_record(tmp_path, monkeypatch, answer, lines)], ["INV-1001"])["months"][0]["note"]
    assert "read by AI, approved by user" in note and "usage left out: the unit is kl, not m³" in note

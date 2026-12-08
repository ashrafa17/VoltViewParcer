"""Phase 4b: the Excel file, tested by reopening it in code."""
import json
from datetime import datetime
from decimal import Decimal
from io import BytesIO
from pathlib import Path

import pytest
from openpyxl import load_workbook

from app.export import MAPPING, WORDS, as_text, to_excel
from app.linker import link
from tests.test_linker import ALL, upload

ROOT = Path(__file__).resolve().parent.parent
TABS = ["Monthly summary", "All documents", "Charges", "Meter reads", "Needs review", "Sources"]


def workbook(result, columns=None):
    return load_workbook(BytesIO(to_excel(result, columns)))


def table(ws):
    """Rows as dicts keyed by header."""
    rows = list(ws.iter_rows(values_only=True))
    return [dict(zip(rows[0], r)) for r in rows[1:]]


def headers(ws):
    return [c.value for c in ws[1]]


@pytest.fixture(scope="module")
def all_ten():
    return workbook(link(upload(*ALL)))


def test_tabs_in_order(all_ten):
    assert all_ten.sheetnames == TABS


def test_monthly_summary_adds_up_and_february_is_one_row(all_ten):
    months = table(all_ten["Monthly summary"])
    assert sum(Decimal(str(m["Total (£)"])) for m in months) == Decimal("9212.63")
    assert sum(m["Usage (m³)"] for m in months) == 2105
    feb = [m for m in months if m["Month"] == "February 2025"]
    assert len(feb) == 1
    assert Decimal(str(feb[0]["Total (£)"])) == Decimal("899.92") and feb[0]["State"] == "Final"


def test_all_documents_shows_the_three_february_rows_together(all_ten):
    docs = table(all_ten["All documents"])
    numbers = [d["Document number"] for d in docs]
    assert numbers[2:5] == ["20010472003", "30000158001", "20010472004"]
    assert [d["Ledger position"] for d in docs[2:5]] == ["Cancelled out", "Cancelled out", "Current"]
    assert {d["Billing period from"] for d in docs[2:5]} == {datetime(2025, 2, 1)}


def test_numbers_are_text_and_dates_and_money_are_real(all_ten):
    ws = all_ten["All documents"]
    number, period_from, total = ws["A2"], ws["C2"], ws["G2"]
    assert number.value == "20010472001" and number.data_type == "s"
    assert isinstance(period_from.value, datetime) and period_from.number_format == "dd/mm/yyyy"
    assert total.value == 953.65 and total.data_type == "n"
    reads = all_ten["Meter reads"]
    assert reads["B2"].value == "980764231" and reads["B2"].data_type == "s"


def test_every_tab_has_frozen_header_filters_and_widths(all_ten):
    for ws in all_ten.worksheets:
        assert ws.freeze_panes == "A2"
        assert ws.auto_filter.ref
        assert ws.column_dimensions["A"].width >= 10


def test_friendly_words(all_ten):
    docs = table(all_ten["All documents"])
    assert {d["Type"] for d in docs} == {"Invoice", "Credit note", "Replacement invoice"}
    assert {d["Review status"] for d in docs} == {"OK, with notes"}


def test_needs_review_says_nothing_to_review_when_empty(all_ten):
    assert table(all_ten["Needs review"]) == [
        {"Document number": "Nothing to review", "File": None, "What's wrong": None,
         "On the bill": None, "We expected": None, "What to do": None, "Outcome": None}]


def test_needs_review_lists_problems_and_missing_documents():
    rows = table(workbook(link(upload("20010472003", "20010472004")))["Needs review"])
    assert any(r["Document number"] == "30000158001" and "not uploaded" in r["What's wrong"] for r in rows)


def test_charges_and_reads_tabs_have_a_row_per_line(all_ten):
    assert len(table(all_ten["Charges"])) == 50    # 5 lines on each of the 10 bills
    reads = table(all_ten["Meter reads"])
    assert len(reads) == 20
    credit = [r for r in reads if r["Document number"] == "30000158001"]
    assert [r["Usage (m³)"] for r in credit] == [-172, -109]


def test_pdf_text_never_becomes_a_formula():
    records = upload("20010472001")
    records[0]["charges"][0]["description"] = '=HYPERLINK("http://example.invalid","click")'
    records[0]["charges"][0]["text"] = "+SUM(1,1)"
    ws = workbook(link(records))["Charges"]
    assert ws["D2"].value == '=HYPERLINK("http://example.invalid","click")' and ws["D2"].data_type == "s"
    assert ws["N2"].data_type == "s"


def test_essentials_is_the_default_and_everything_adds_columns():
    mapping = json.loads(MAPPING.read_text(encoding="utf-8"))
    tab = next(t for t in mapping["tabs"] if t["key"] == "documents")
    header_of = {c["field"]: c["header"] for c in tab["columns"]}
    result = link(upload("20010472001"))
    essentials = headers(workbook(result)["All documents"])
    everything = headers(workbook(result, tab["presets"]["Everything"])["All documents"])
    in_order = [c["field"] for c in tab["columns"]]
    assert essentials == [header_of[f] for f in in_order if f in tab["locked"] + tab["presets"]["Essentials"]]
    assert everything == [header_of[f] for f in in_order]   # Everything = all 31 columns, in mapping order
    assert len(essentials) == 15 and len(everything) == 31


def test_locked_columns_are_added_back():
    ws = workbook(link(upload("20010472001")), ["site"])["All documents"]
    assert headers(ws) == ["Document number", "Type", "Billing period from", "Billing period to",
                           "Review status", "Ledger position", "Total (£)", "Site"]


def test_unknown_column_is_refused():
    with pytest.raises(ValueError):
        to_excel(link(upload("20010472001")), ["password"])


def test_no_excel_names_in_the_code():
    mapping = json.loads(MAPPING.read_text(encoding="utf-8"))
    names = {t["name"] for t in mapping["tabs"]} | {c["header"] for t in mapping["tabs"] for c in t["columns"]}
    names = {n for n in names if " " in n or "(" in n}   # skip one-word headers like "Type"
    names -= set(WORDS.values())   # "Needs review" is also a review-status word, which export.py may hold
    for module in ("parser", "checks", "linker", "export"):
        source = (ROOT / "app" / f"{module}.py").read_text(encoding="utf-8")
        assert [n for n in names if f'"{n}"' in source] == [], module


def test_m3_per_day_rounds_half_up():
    from app.export import read_row
    rec = {"invoiceNumber": "1", "ledgerPosition": "current"}
    read = {"meterSerialNumber": "9", "startDate": "2025-01-01", "endDate": "2025-01-09", "startReading": 0,
            "endReading": 1, "startType": "actual", "endType": "actual", "consumption": 1, "page": 4, "text": ""}
    assert read_row(rec, read)["perDay"] == Decimal("0.13")   # 1 m³ over 8 days = 0.125


def test_unconfirmed_money_is_blank_and_awaiting_review_has_its_own_column():
    from app.parser import add_issue
    good, bad = upload("20010472001", "20010472002")
    add_issue(bad, "money", "review", "Page 1 says £1,000.00 but page 4 says £1,006.69.")
    ws = workbook(link([good, bad]))["Monthly summary"]
    cols = headers(ws)
    assert cols[cols.index("Total (£)") + 1] == "Awaiting review (£)"
    jan = [m for m in table(ws) if m["Month"] == "January 2025"][0]
    assert all(jan[c] is None for c in ("Water (£)", "Wastewater (£)", "Sundry (£)", "Net (£)", "VAT (£)",
                                        "Total (£)"))
    assert (jan["Awaiting review (£)"], jan["Usage (m³)"]) == (1006.69, 245)
    dec = [m for m in table(ws) if m["Month"] == "December 2024"][0]
    assert (dec["Total (£)"], dec["Awaiting review (£)"]) == (953.65, None)


def test_json_writes_money_as_exact_numbers():
    from app.export import to_json
    text = to_json({"a": Decimal("1152.89"), "b": [Decimal("-0.10"), Decimal("2.092500")], "c": 3, "d": None})
    assert text == '{"a": 1152.89, "b": [-0.1, 2.0925], "c": 3, "d": null}'
    assert json.loads(text, parse_float=Decimal)["a"] == Decimal("1152.89")


def test_json_refuses_a_number_it_cannot_write_exactly():
    from app.export import to_json
    with pytest.raises(ValueError):
        to_json({"a": Decimal("1234567890.123456789")})


def test_json_of_all_ten_reads_back_to_the_same_totals():
    from app.export import to_json
    back = json.loads(to_json(link(upload(*ALL))), parse_float=Decimal)
    assert back["totals"]["total"] == Decimal("9212.63")
    assert sum(d["totalAmount"] for d in back["documents"] if d["ledgerPosition"] == "current") == Decimal("9212.63")


# ---------- Phase 7b: column picker ----------

def test_column_groups_cover_every_optional_column_once():
    tab = next(t for t in json.loads(MAPPING.read_text(encoding="utf-8"))["tabs"] if t["key"] == "documents")
    grouped = [f for g in tab["groups"] for f in g["fields"]]
    optional = [c["field"] for c in tab["columns"] if c["field"] not in tab["locked"]]
    assert sorted(grouped) == sorted(optional) and len(grouped) == len(set(grouped))


def test_preview_text_uses_the_same_thousands_separator_as_the_spreadsheet():
    assert (as_text(1234), as_text(219), as_text(Decimal("1234.5"))) == ("1,234", "219", "1,234.50")

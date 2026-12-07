"""The expected-values table from claude_code_prompt.md, one test per bill.

Never change a value here to make a test pass.
"""
from decimal import Decimal
from pathlib import Path

import pytest

from app.parser import parse_file

DESIGN = Path(__file__).resolve().parent.parent / "bills" / "design"

# number: (type, issued, period start, period end, reads, m3, water, wastewater, total)
EXPECTED = {
    "20010472001": ("invoice", "2025-01-01", "2024-12-01", "2024-12-31", "14380E 14530V 14612E", 232, "573.55", "380.10", "953.65"),
    "20010472002": ("invoice", "2025-02-01", "2025-01-01", "2025-01-31", "14612E 14778V 14857E", 245, "605.69", "401.00", "1006.69"),
    "20010472003": ("invoice", "2025-03-01", "2025-02-01", "2025-02-28", "14857E 15029V 15138E", 281, "694.69", "458.20", "1152.89"),
    "30000158001": ("credit_note", "2025-03-10", "2025-02-01", "2025-02-28", "14857E 15029V 15138E", -281, "-694.69", "-458.20", "-1152.89"),
    "20010472004": ("replacement_invoice", "2025-03-10", "2025-02-01", "2025-02-28", "14857E 15029V 15076V", 219, "541.41", "358.51", "899.92"),
    "20010472005": ("invoice", "2025-04-01", "2025-03-01", "2025-03-31", "15076V 15266V 15332E", 256, "632.89", "418.69", "1051.58"),
    "20010472006": ("invoice", "2025-05-01", "2025-04-01", "2025-04-30", "15332E 15507V 15595E", 263, "729.09", "480.59", "1209.68"),
    "20010472007": ("invoice", "2025-06-01", "2025-05-01", "2025-05-31", "15595E 15786V 15877E", 282, "781.76", "515.00", "1296.76"),
    "20010472008": ("invoice", "2025-07-01", "2025-06-01", "2025-06-30", "15877E 16096V 16175E", 298, "826.11", "543.51", "1369.62"),
    "20010472009": ("invoice", "2025-08-01", "2025-07-01", "2025-07-31", "16175E 16405V 16485E", 310, "859.39", "565.34", "1424.73"),
}

TYPE_LETTER = {"estimated": "E", "actual": "V"}


def money(value):
    # str() first so a float like 541.41 compares exactly, not as 541.4099999...
    return None if value is None else Decimal(str(value))


def reads_text(readings):
    """Opening read of the first period, then the closing read of each period: '14857E 15029V 15076V'."""
    if not readings:
        return ""
    first = readings[0]
    parts = [f"{first['startReading']}{TYPE_LETTER.get(first['startType'], '?')}"]
    parts += [f"{r['endReading']}{TYPE_LETTER.get(r['endType'], '?')}" for r in readings]
    return " ".join(parts)


def find_pdf(number):
    matches = list(DESIGN.glob(f"*_{number}.pdf"))
    assert len(matches) == 1, f"expected one PDF for {number} in bills/design, found {len(matches)}"
    return matches[0]


@pytest.mark.parametrize("number", EXPECTED)
def test_bill_matches_expected_values(number):
    doc_type, issued, start, end, reads, m3, water, waste, total = EXPECTED[number]
    rec = parse_file(find_pdf(number))

    assert rec["invoiceNumber"] == number
    assert rec["documentType"] == doc_type
    assert rec["invoiceDate"] == issued
    assert rec["chargeStartDate"] == start
    assert rec["chargeEndDate"] == end
    assert reads_text(rec["meterReadings"]) == reads
    assert rec["consumption"]["total"] == m3
    assert money(rec["waterAmount"]) == Decimal(water)
    assert money(rec["wastewaterAmount"]) == Decimal(waste)
    assert money(rec["totalAmount"]) == Decimal(total)
    # Facts true of all 10: VAT is zero so net equals total, one account, one meter.
    assert money(rec["vatAmount"]) == Decimal("0.00")
    assert money(rec["netAmount"]) == Decimal(total)
    assert rec["supplierAccountNumber"] == "7042861"
    assert {r["meterSerialNumber"] for r in rec["meterReadings"]} == {"980764231"}


def test_table_adds_up_to_stated_totals():
    """Guards the table itself: all 10 rows add up to £9,212.63 and 2,105 m³ as the brief says.

    This adds every row, which matches only because the credit note cancels 003 exactly.
    The real totals test (counting only current documents) comes with the linker in Phase 4.
    """
    assert sum(Decimal(v[8]) for v in EXPECTED.values()) == Decimal("9212.63")
    assert sum(v[5] for v in EXPECTED.values()) == 2105

"""Phase 4a: linking documents and monthly totals, for the uploads listed in the brief."""
import copy
from decimal import Decimal
from functools import cache
from pathlib import Path

import pytest

from app.checks import check_record
from app.linker import link
from app.parser import add_issue, parse_file

DESIGN = Path(__file__).resolve().parent.parent / "bills" / "design"
ALL = ["20010472001", "20010472002", "20010472003", "30000158001", "20010472004",
       "20010472005", "20010472006", "20010472007", "20010472008", "20010472009"]


@cache
def _parsed(number):
    return check_record(parse_file(next(DESIGN.glob(f"*_{number}.pdf"))))


def upload(*numbers):
    """Fresh copies, so one test's linking can't leak into another."""
    return [copy.deepcopy(_parsed(n)) for n in numbers]


def positions(result):
    return {r["invoiceNumber"]: r["ledgerPosition"] for r in result["documents"]}


def missing(result):
    return {m["number"]: m["month"] for m in result["missingDocuments"]}


def issue_types(result, number):
    return {i["type"] for r in result["documents"] if r["invoiceNumber"] == number for i in r["issues"]}


def month(result, label):
    rows = [m for m in result["months"] if m["month"] == label]
    assert len(rows) == 1
    return rows[0]


def test_all_ten():
    result = link(upload(*ALL))
    assert result["totals"] == {"total": Decimal("9212.63"), "awaitingReview": Decimal("0"), "usage": 2105}
    feb = month(result, "February 2025")
    assert (feb["total"], feb["usage"], feb["state"]) == (Decimal("899.92"), 219, "Final")
    assert sum(m["total"] for m in result["months"]) == Decimal("9212.63")
    assert positions(result)["20010472003"] == positions(result)["30000158001"] == "cancelled_out"
    assert positions(result)["20010472004"] == "current"
    assert missing(result) == {} and result["messages"] == []
    # The odd estimate on 003 and its credit note becomes a note once they cancel out.
    assert all(r["reviewStatus"] == "ok_with_notes" for r in result["documents"])


def test_only_003():
    result = link(upload("20010472003"))
    assert positions(result) == {"20010472003": "current"}
    assert "notCheckedAlone" in issue_types(result, "20010472003")
    assert result["totals"]["total"] == Decimal("1152.89")


def test_003_and_005():
    result = link(upload("20010472003", "20010472005"))
    # 005's statement names the credit note and replacement; we can't tell their month from that alone.
    assert missing(result) == {"30000158001": None, "20010472004": None}
    assert len(result["messages"]) == 2 and "may be incomplete" in result["messages"][0]
    # 005 starts from 15076, but 003 ended at its estimate 15138.
    assert "readsDontCarryOver" in issue_types(result, "20010472005")
    assert result["totals"]["total"] == Decimal("2204.47")


def test_only_the_credit_note():
    result = link(upload("30000158001"))
    assert positions(result) == {"30000158001": "unresolved"}
    assert missing(result) == {"20010472003": "February 2025", "20010472004": "February 2025"}
    assert result["totals"]["total"] == Decimal("0")
    assert month(result, "February 2025")["state"] == "Provisional"


def test_credit_note_and_004():
    result = link(upload("30000158001", "20010472004"))
    assert positions(result) == {"30000158001": "unresolved", "20010472004": "current"}
    assert missing(result) == {"20010472003": "February 2025"}
    assert result["totals"]["total"] == Decimal("899.92")
    assert month(result, "February 2025")["state"] == "Provisional"


def test_003_and_004():
    result = link(upload("20010472003", "20010472004"))
    assert positions(result) == {"20010472003": "cancelled_out", "20010472004": "current"}
    assert missing(result) == {"30000158001": "February 2025"}
    assert "cancelledByMissingCredit" in issue_types(result, "20010472003")
    assert result["totals"]["total"] == Decimal("899.92")


def test_003_and_credit_note():
    result = link(upload("20010472003", "30000158001"))
    assert positions(result) == {"20010472003": "cancelled_out", "30000158001": "cancelled_out"}
    assert missing(result) == {"20010472004": "February 2025"}
    assert result["totals"]["total"] == Decimal("0")
    assert month(result, "February 2025")["state"] == "Provisional"


def test_001_twice():
    result = link(upload("20010472001", "20010472001"))
    assert [r["ledgerPosition"] for r in result["documents"]] == ["current", "duplicate"]
    assert result["totals"]["total"] == Decimal("953.65")


def test_001_002_006():
    result = link(upload("20010472001", "20010472002", "20010472006"))
    assert issue_types(result, "20010472006") >= {"gap", "readsDontCarryOver"}
    assert issue_types(result, "20010472002") & {"gap", "readsDontCarryOver"} == set()
    assert result["totals"]["total"] == Decimal("3170.02")


def test_same_number_different_figures():
    a, b = upload("20010472001", "20010472001")
    b["totalAmount"] = Decimal("999.99")
    result = link([a, b])
    assert [r["ledgerPosition"] for r in result["documents"]] == ["unresolved", "unresolved"]
    assert all(r["reviewStatus"] == "needs_review" for r in result["documents"])
    assert result["totals"]["total"] == Decimal("0")


def test_credit_smaller_than_invoice_is_an_adjustment():
    invoice, credit = upload("20010472003", "30000158001")
    credit["totalAmount"] = Decimal("-500.00")
    result = link([invoice, credit])
    assert positions(result) == {"20010472003": "current", "30000158001": "adjustment"}
    assert "partialCredit" in issue_types(result, "30000158001")
    assert result["totals"]["total"] == Decimal("652.89")


def test_credit_bigger_than_invoice_is_unresolved():
    invoice, credit = upload("20010472003", "30000158001")
    credit["totalAmount"] = Decimal("-2000.00")
    result = link([invoice, credit])
    assert positions(result) == {"20010472003": "current", "30000158001": "unresolved"}


def test_document_that_failed_a_money_check_is_left_out_and_month_is_provisional():
    good, bad = upload("20010472001", "20010472002")
    add_issue(bad, "money", "review", "made-up failure")
    result = link([good, bad])
    assert result["totals"]["total"] == Decimal("953.65")
    assert month(result, "January 2025")["state"] == "Provisional"
    assert month(result, "December 2024")["state"] == "Final"


def test_linking_twice_gives_the_same_answer():
    records = upload(*ALL)
    first = copy.deepcopy(link(records))
    assert link(first["documents"]) == first


@pytest.mark.parametrize("start,end,label", [
    ("2025-02-01", "2025-02-28", "February 2025"),
    ("2025-02-15", "2025-03-14", "February – March 2025"),
    ("2024-12-15", "2025-01-14", "December 2024 – January 2025"),
])
def test_period_across_months_keeps_both_months(start, end, label):
    from app.linker import month_label
    assert month_label({"chargeStartDate": start, "chargeEndDate": end}) == label


# ---------- review fixes ----------

def test_mismatched_credit_without_replacement_flags_both_and_month_is_provisional():
    invoice, credit = upload("20010472003", "30000158001")
    credit["totalAmount"] = Decimal("-2000.00")
    result = link([invoice, credit])
    assert positions(result) == {"20010472003": "current", "30000158001": "unresolved"}
    assert "creditNotMatched" in issue_types(result, "20010472003")
    assert "creditNotMatched" in issue_types(result, "30000158001")
    assert result["totals"]["total"] == Decimal("1152.89")
    assert month(result, "February 2025")["state"] == "Provisional"


def test_mismatched_credit_with_replacement_counts_only_the_replacement():
    invoice, replacement, credit = upload("20010472003", "20010472004", "30000158001")
    credit["totalAmount"] = Decimal("-1000.00")
    result = link([invoice, replacement, credit])
    assert positions(result) == {"20010472003": "unresolved", "20010472004": "current",
                                 "30000158001": "unresolved"}
    assert "creditNotMatched" in issue_types(result, "20010472003")
    assert "creditNotMatched" in issue_types(result, "30000158001")
    assert result["totals"]["total"] == Decimal("899.92")
    assert month(result, "February 2025")["state"] == "Provisional"


@pytest.mark.parametrize("field", ["chargeStartDate", "chargeEndDate", "supplierAccountNumber"])
def test_missing_value_is_never_a_match(field):
    invoice, credit = upload("20010472003", "30000158001")
    invoice[field] = credit[field] = None   # equal, but missing
    result = link([invoice, credit])
    assert positions(result)["30000158001"] == "unresolved"
    assert positions(result)["20010472003"] != "cancelled_out"


@pytest.mark.parametrize("which", ["invoice", "credit"])
def test_missing_amount_is_never_a_match(which):
    invoice, credit = upload("20010472003", "30000158001")
    doc = invoice if which == "invoice" else credit
    doc["totalAmount"] = None
    add_issue(doc, "missingValue", "review", "We couldn't read the total charges on this bill.")  # as the checks would
    result = link([invoice, credit])
    assert positions(result)["30000158001"] == "unresolved"
    assert positions(result)["20010472003"] != "cancelled_out"


def test_partial_credit_with_replacement_counts_only_the_replacement():
    invoice, replacement, credit = upload("20010472003", "20010472004", "30000158001")
    credit["totalAmount"] = Decimal("-500.00")   # smaller, same account and period: an adjustment on its own
    result = link([invoice, replacement, credit])
    assert positions(result) == {"20010472003": "unresolved", "20010472004": "current",
                                 "30000158001": "unresolved"}
    assert "creditNotMatched" in issue_types(result, "20010472003")
    assert "creditNotMatched" in issue_types(result, "30000158001")
    assert result["totals"]["total"] == Decimal("899.92")
    assert month(result, "February 2025")["state"] == "Provisional"


@pytest.mark.parametrize("field", ["totalAmount", "netAmount", "waterAmount", "consumption"])
def test_empty_value_without_a_flag_is_left_out_not_a_crash(field):
    """Records sent back to the server (Phase 6) may have been edited, so a missing value may carry no flag."""
    good, edited = upload("20010472001", "20010472002")
    if field == "consumption":
        edited["consumption"]["total"] = None
    else:
        edited[field] = None
    result = link([good, edited])
    if field == "consumption":
        # Phase 5: missing usage leaves only the usage out; the money still counts.
        assert result["totals"]["total"] == Decimal("1960.34") and result["totals"]["usage"] == 232
    else:
        assert result["totals"]["total"] == Decimal("953.65")
    assert month(result, "January 2025")["state"] == "Provisional"


# ---------- what leaves a bill out (Phase 5 fixes) ----------

def checked_without(number, field):
    """Parse a design bill, blank one value as if the PDF hadn't given it, then run the real checks."""
    rec = parse_file(next(DESIGN.glob(f"*_{number}.pdf")))
    rec[field] = None
    return check_record(rec)


@pytest.mark.parametrize("field, words", [("invoiceDate", "bill date"), ("dueDate", "due date")])
def test_missing_issue_or_due_date_still_counts_but_month_is_provisional(field, words):
    good, dateless = upload("20010472001")[0], checked_without("20010472002", field)
    result = link([good, dateless])
    assert dateless["reviewStatus"] == "needs_review"
    assert result["totals"]["total"] == Decimal("1960.34")
    assert result["totals"]["usage"] == 477
    jan = month(result, "January 2025")
    assert (jan["total"], jan["usage"], jan["awaitingReview"], jan["state"]) == \
        (Decimal("1006.69"), 245, None, "Provisional")
    assert words in jan["note"]


def test_money_awaiting_review_still_counts_usage():
    good, bad = upload("20010472001", "20010472002")
    add_issue(bad, "money", "review", "Page 1 says £1,000.00 but page 4 says £1,006.69.")
    result = link([good, bad])
    assert result["totals"] == {"total": Decimal("953.65"), "awaitingReview": Decimal("1006.69"), "usage": 477}
    jan = month(result, "January 2025")
    assert all(jan[k] is None for k in ("water", "wastewater", "sundry", "net", "vat", "total"))
    assert (jan["usage"], jan["awaitingReview"], jan["state"]) == (245, Decimal("1006.69"), "Provisional")
    assert jan["note"] == "20010472002 awaiting review: Page 1 says £1,000.00 but page 4 says £1,006.69."


def test_reads_problem_leaves_usage_out_but_money_counts():
    good, bad = upload("20010472001", "20010472002")
    add_issue(bad, "reads", "review", "A meter reading doesn't add up.")
    result = link([good, bad])
    assert result["totals"] == {"total": Decimal("1960.34"), "awaitingReview": Decimal("0"), "usage": 232}
    jan = month(result, "January 2025")
    assert (jan["total"], jan["usage"], jan["state"]) == (Decimal("1006.69"), None, "Provisional")
    assert jan["note"] == "20010472002 usage left out: A meter reading doesn't add up."


@pytest.mark.parametrize("kind", ["period", "pages", "sign", "missingAmount"])
def test_period_pages_sign_or_amount_problem_leaves_money_out(kind):
    good, bad = upload("20010472001", "20010472002")
    add_issue(bad, kind, "review", "made-up failure")
    result = link([good, bad])
    assert result["totals"]["total"] == Decimal("953.65")
    assert result["totals"]["awaitingReview"] == Decimal("1006.69")


def test_month_with_some_confirmed_and_some_awaiting_shows_both():
    invoice, other = upload("20010472001", "20010472002")
    # Make 002 a second bill for December, then fail its money check.
    other["chargeStartDate"], other["chargeEndDate"] = invoice["chargeStartDate"], invoice["chargeEndDate"]
    other["invoiceNumber"] = "20010479999"
    add_issue(other, "money", "review", "made-up failure")
    result = link([invoice, other])
    dec = month(result, "December 2024")
    assert (dec["total"], dec["awaitingReview"]) == (Decimal("953.65"), Decimal("1006.69"))


# ---------- before Phase 6 ----------

def test_month_is_provisional_when_a_counted_bill_needs_review():
    first, second = upload("20010472001", "20010472002")
    add_issue(second, "oddEstimate", "review", "The estimate may be wrong.")
    result = link([first, second])
    jan = month(result, "January 2025")
    assert (jan["total"], jan["usage"], jan["state"]) == (Decimal("1006.69"), 245, "Provisional")
    assert jan["note"] == "20010472002 needs review: The estimate may be wrong."
    assert month(result, "December 2024")["state"] == "Final"


def test_single_upload_is_provisional_and_not_checked_against_others():
    result = link(upload("20010472001"))
    dec = month(result, "December 2024")
    assert (dec["total"], dec["state"], dec["note"]) == \
        (Decimal("953.65"), "Provisional", "Not checked against other documents.")


# ---------- Phase 6b: which bills can be accepted ----------

def approval(rec):
    return rec["approval"]


def test_a_bill_with_only_a_money_problem_can_be_accepted_and_then_counts():
    good, bad = upload("20010472001", "20010472002")
    add_issue(bad, "money", "review", "A charge line doesn't add up.")
    assert approval(link([good, bad])["documents"][1]) == {"allowed": True, "approved": False}
    result = link([good, bad], approved=["20010472002"])
    assert approval(bad) == {"allowed": True, "approved": True}
    assert result["totals"] == {"total": Decimal("1960.34"), "awaitingReview": Decimal("0"), "usage": 477}
    assert bad["reviewStatus"] == "needs_review"
    jan = month(result, "January 2025")
    assert jan["state"] == "Final" and jan["note"].startswith("20010472002 accepted by user")


@pytest.mark.parametrize("kind", ["sign", "period", "pages", "unknownLayout", "missingAmount"])
def test_never_allowed_with_other_problems(kind):
    good, bad = upload("20010472001", "20010472002")
    add_issue(bad, "money", "review", "A charge line doesn't add up.")
    add_issue(bad, kind, "review", "made-up failure")
    result = link([good, bad], approved=["20010472002"])
    assert approval(bad) == {"allowed": False, "approved": False}
    assert result["totals"]["total"] == Decimal("953.65")


def test_never_allowed_when_page_1_does_not_add_up():
    good, bad = upload("20010472001", "20010472002")
    add_issue(bad, "money", "review", "made-up failure")
    bad["netAmount"] += Decimal("1.00")
    link([good, bad])
    assert approval(bad)["allowed"] is False


def test_never_allowed_for_a_credit_note_or_a_bill_with_no_problem():
    result = link(upload("20010472003", "30000158001", "20010472004"))
    assert all(not approval(d)["allowed"] for d in result["documents"])


def test_month_stays_provisional_if_something_else_is_open():
    good, bad = upload("20010472001", "20010472002")
    other = upload("20010472003")[0]
    other["chargeStartDate"], other["chargeEndDate"] = bad["chargeStartDate"], bad["chargeEndDate"]
    other["invoiceNumber"] = "20010479999"
    add_issue(bad, "money", "review", "made-up failure")
    add_issue(other, "money", "review", "made-up failure")
    result = link([good, bad, other], approved=["20010472002"])
    jan = month(result, "January 2025")
    assert jan["state"] == "Provisional" and jan["total"] == Decimal("1006.69")

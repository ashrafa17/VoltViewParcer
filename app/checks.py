"""Checks on one document. Every failure adds a 'review' issue, so the record becomes needs_review.

No difference is allowed unless stated. Money is compared as Decimal, to the penny.
"""
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from app.parser import add_issue, review_status

# Daily use in one read period more than this much above another, on a bill with an estimate, needs review.
ODD_USE_LIMIT = Decimal("0.5")
VAT_TOLERANCE = Decimal("0.01")   # per charge line
PENNY = Decimal("0.01")

# Missing values Hannah would notice, in plain words.
REQUIRED = {
    "invoiceNumber": "bill number", "invoiceDate": "bill date", "supplierAccountNumber": "account number",
    "chargeStartDate": "start of the billing period", "chargeEndDate": "end of the billing period",
    "waterAmount": "water charges", "wastewaterAmount": "wastewater charges", "sundryAmount": "sundry charges",
    "netAmount": "total before VAT", "vatAmount": "VAT", "totalAmount": "total charges",
    "previousBalance": "previous balance", "paymentsReceived": "payments received",
    "balanceBroughtForward": "balance brought forward",
}
REQUIRED_ON_INVOICES = {"dueDate": "due date", "amountToPay": "amount to pay"}
# A missing date needs review but doesn't stop the amounts counting. A missing amount does.
DATES = {"invoiceDate", "dueDate"}
AMOUNTS = {"waterAmount", "wastewaterAmount", "sundryAmount", "netAmount", "vatAmount", "totalAmount",
           "previousBalance", "paymentsReceived", "balanceBroughtForward", "amountToPay"}
INVOICES = ("invoice", "replacement_invoice")


def check_record(rec):
    """Run every check on one parsed record. Rejected files are left as they are.

    The page checks run first. If the pages are wrong (or the layout is unknown) the other checks are
    skipped: every value would be misread, and the page problem is the one Hannah needs to fix.
    """
    if rec["reviewStatus"] == "rejected":
        return rec
    try:
        before = len(rec["issues"])
        check_pages(rec)
        if rec["layout"] is not None and len(rec["issues"]) == before:
            for check in (check_missing, check_lines, check_totals, check_sign, check_balance, check_period,
                          check_reads):
                check(rec)
    except Exception:
        # One document must never stop the batch. The linker leaves a checkFailed document out of the totals.
        fail(rec, "checkFailed", "Something went wrong while checking this bill, so it couldn't be fully "
                                 "checked. Please check it by hand.", None, None)
    rec["reviewStatus"] = review_status(rec["issues"])
    return rec


def check_missing(rec):
    required = dict(REQUIRED, **(REQUIRED_ON_INVOICES if rec["documentType"] in INVOICES else {}))
    for field, words in required.items():
        if rec[field] is None:
            kind = "missingDate" if field in DATES else "missingAmount" if field in AMOUNTS else "missingValue"
            fail(rec, kind, f"We couldn't read the {words} on this bill.", words, None)
    if rec["documentType"] == "unknown":
        fail(rec, "missingValue", "We couldn't tell whether this is a bill or a credit note.", None, None)
    if rec["consumption"]["total"] is None:
        fail(rec, "missingValue", "We couldn't read the water used (m³) on page 4.", None, None)
    if not rec["meterReadings"]:
        fail(rec, "missingValue", "We couldn't find any meter readings on page 4.", None, None)
    if not rec["charges"]:
        fail(rec, "missingValue", "We couldn't find any charge lines on page 4.", None, None)
    for key, words in (("page4TotalAmount", "bill totals"), ("page4ChargePeriod", "billing period")):
        if key not in rec["evidence"]:
            fail(rec, "missingValue", f"We couldn't find the {words} on page 4.", None, None)


def check_pages(rec):
    """Pages complete and in order (from 'Page N of M'), all from one document (footers), matching the header."""
    ev = rec["evidence"]
    markers = {int(k.removeprefix("pageMarkerPage")): v for k, v in ev.items() if k.startswith("pageMarkerPage")}
    footers = {int(k.removeprefix("footerPage")): v for k, v in ev.items() if k.startswith("footerPage")}
    if not markers and not footers:
        if rec["layout"] is not None:
            fail(rec, "pages", "We couldn't find page numbers on this document.", None, None)
        return
    counts = {m["value"][1] for m in markers.values()}
    if len(counts) > 1:
        fail(rec, "pages", "The pages don't agree on how many pages the document has.", None, sorted(counts))
    count = max(counts) if counts else max(footers)
    for n in range(1, max([count, *markers, *footers]) + 1):
        marker = markers.get(n)
        if marker is None:
            fail(rec, "pages", f"Page {n} of {count} is missing or has no page number.", f"Page {n} of {count}", None)
        elif marker["value"] != [n, count]:
            fail(rec, "pages", f"The pages are out of order: page {n} of the file is marked '{marker['text']}'.",
                 f"Page {n} of {count}", marker["text"])
        if marker is not None and n not in footers:
            fail(rec, "pages", f"Page {n} has no account and bill number at the bottom.", None, None)

    texts = {f["text"] for f in footers.values()}
    if len(texts) > 1:
        fail(rec, "pages", "The pages seem to come from more than one document: their footers say "
                           + " and ".join(f"'{t}'" for t in sorted(texts)) + ".", None, sorted(texts))
    if not footers:
        return
    first = footers[min(footers)]
    f = first["value"]
    kind = {"credit_note": "Credit note", "invoice": "Bill", "replacement_invoice": "Bill"}.get(rec["documentType"])
    header = {"account": rec["supplierAccountNumber"], "kind": kind, "number": rec["invoiceNumber"]}
    if any(value is not None and value != f[key] for key, value in header.items()):
        fail(rec, "pages", f"The page footers ('{first['text']}') don't match the bill's header "
                           f"(account {header['account']}, {kind} {header['number']}).",
             f"Account {header['account']} | {kind} {header['number']}", first["text"])


def check_lines(rec):
    for c in rec["charges"]:
        line = c["text"]
        expected_net = pennies(c["rate"] * c["quantity"])
        if expected_net != c["netAmount"]:
            fail(rec, "money", f"A charge line doesn't add up: {c['rate']} × {c['quantity']} should be "
                               f"{gbp(expected_net)}, but the bill shows {gbp(c['netAmount'])}.",
                 expected_net, line)
        if c["netAmount"] + c["vatAmount"] != c["totalAmount"]:
            fail(rec, "money", f"A charge line's charge plus VAT doesn't equal its total: \"{line}\"",
                 c["netAmount"] + c["vatAmount"], line)
        if c["vatRate"] is None:
            fail(rec, "vat", f"A charge line has a VAT code we don't know ('{c['vatCode']}'): \"{line}\"",
                 "Z or S", c["vatCode"])
        elif abs(pennies(c["netAmount"] * c["vatRate"] / 100) - c["vatAmount"]) > VAT_TOLERANCE:
            expected_vat = pennies(c["netAmount"] * c["vatRate"] / 100)
            fail(rec, "vat", f"A charge line's VAT doesn't match its VAT code {c['vatCode']} "
                             f"({c['vatRate']}%): we expected {gbp(expected_vat)}.", expected_vat, line)


def check_totals(rec):
    lines = rec["charges"]
    water, waste, sundry = rec["waterAmount"], rec["wastewaterAmount"], rec["sundryAmount"]
    net, vat, total = rec["netAmount"], rec["vatAmount"], rec["totalAmount"]
    if lines and known(sundry, net):
        same(rec, "money", "The charge lines on page 4 plus sundry charges don't add up to the total before VAT.",
             sum(c["netAmount"] for c in lines) + sundry, net)
    if lines and known(vat):
        same(rec, "vat", "The VAT on the charge lines doesn't add up to the VAT on page 1.",
             sum(c["vatAmount"] for c in lines), vat)
    for category, amount, words in (("water", water, "water"), ("wastewater", waste, "wastewater")):
        if lines and known(amount):
            same(rec, "money", f"The {words} charge lines on page 4 don't add up to the {words} charges on page 1.",
                 sum(c["netAmount"] for c in lines if c["category"] == category), amount)
    if known(water, waste, sundry, net):
        same(rec, "money", "Water, wastewater and sundry charges don't add up to the total before VAT.",
             water + waste + sundry, net)
    if known(net, vat, total):
        same(rec, "money", "The total before VAT plus VAT doesn't equal the total charges.", net + vat, total)
    for field, key, words in (("netAmount", "page4NetAmount", "total before VAT"),
                              ("vatAmount", "page4VatAmount", "VAT"),
                              ("totalAmount", "page4TotalAmount", "total")):
        page4 = rec["evidence"].get(key, {}).get("value")
        if known(rec[field], page4) and rec[field] != page4:
            fail(rec, "money", f"The {words} doesn't match between pages: page 1 says {gbp(rec[field])} "
                               f"but page 4 says {gbp(page4)}.", page4, rec[field])


def check_sign(rec):
    total = rec["totalAmount"]
    if total is None:
        return
    if rec["documentType"] == "credit_note" and total >= 0:
        fail(rec, "sign", f"This is a credit note, but its total ({gbp(total)}) is not a credit.",
             "a negative amount", total)
    if rec["documentType"] in INVOICES and total <= 0:
        fail(rec, "sign", f"This is a bill, but its total ({gbp(total)}) is not a charge.",
             "a positive amount", total)


def check_balance(rec):
    previous, payments, bbf = rec["previousBalance"], rec["paymentsReceived"], rec["balanceBroughtForward"]
    credits = rec["creditsAndRebills"] or Decimal("0")   # the line only appears when there are credits
    if known(previous, payments, bbf):
        same(rec, "balance", "Previous balance, payments and credits don't add up to the balance brought forward.",
             previous + payments + credits, bbf)
    # An older unpaid balance makes "Please pay" bigger than this month's charges. That is valid.
    if rec["documentType"] in INVOICES and known(bbf, rec["totalAmount"], rec["amountToPay"]):
        same(rec, "balance", "Balance brought forward plus this bill's total doesn't equal the amount to pay.",
             bbf + rec["totalAmount"], rec["amountToPay"])


def check_period(rec):
    start, end, issued = rec["chargeStartDate"], rec["chargeEndDate"], rec["invoiceDate"]
    if not known(start, end):
        return
    page4 = rec["evidence"].get("page4ChargePeriod")
    if page4 and page4["value"] != f"{start} to {end}":
        fail(rec, "period", "The billing period on page 1 doesn't match the one on page 4.",
             f"{start} to {end}", page4["value"])
    start, end = date.fromisoformat(start), date.fromisoformat(end)
    if start >= end:
        fail(rec, "period", "The billing period ends before it starts.", None, f"{start} to {end}")
    if issued and end > date.fromisoformat(issued):
        fail(rec, "period", "The billing period ends after the bill was issued.", f"on or before {issued}", str(end))
    days = (end - start).days + 1
    for c in rec["charges"]:
        if c["unit"] == "days" and abs(c["quantity"]) != days:
            fail(rec, "period", f"A daily charge is for {abs(c['quantity'])} days, but the billing period "
                                f"has {days} days.", days, c["text"])


def check_reads(rec):
    reads = rec["meterReadings"]
    if not reads:
        return
    sign = -1 if rec["documentType"] == "credit_note" else 1
    meters = {r["meterSerialNumber"] for r in reads}
    if len(meters) > 1:
        fail(rec, "reads", f"This bill has more than one meter ({', '.join(sorted(meters))}). "
                           "Please check it by hand.", "one meter", sorted(meters))
    for r in reads:
        if r["endReading"] - r["startReading"] != r["consumption"] * sign:
            fail(rec, "reads", f"A meter reading doesn't add up: {r['endReading']} − {r['startReading']} is "
                               f"{r['endReading'] - r['startReading']}, but the bill shows {abs(r['consumption'])}.",
                 r["endReading"] - r["startReading"], r["text"])
        for kind in (r["startType"], r["endType"]):
            if kind not in ("actual", "estimated"):
                fail(rec, "reads", f"A meter reading has a read type we don't know ('{kind}').", "V or E", r["text"])
        if r["startDate"] is None or r["endDate"] is None:
            fail(rec, "reads", "A meter reading has a date we couldn't read.", None, r["text"])
    total = rec["consumption"]["total"]
    if total is not None and len(meters) == 1:
        same(rec, "reads", "The meter readings don't add up to the water used shown for the meter.",
             sum(r["consumption"] for r in reads), total)

    estimates = [(r["startReading"], r["startDate"]) for r in reads if r["startType"] == "estimated"]
    estimates += [(r["endReading"], r["endDate"]) for r in reads if r["endType"] == "estimated"]
    if not estimates:
        return
    listed = " and ".join(f"{reading} on {date.fromisoformat(day):%d/%m/%Y}" if day else str(reading)
                          for reading, day in estimates)
    words = "estimated meter readings" if len(estimates) > 1 else "an estimated meter reading"
    add_issue(rec, "estimatedRead", "note", f"This bill uses {words} ({listed}).")
    daily = []
    for r in reads:
        if r["startDate"] and r["endDate"]:
            days = (date.fromisoformat(r["endDate"]) - date.fromisoformat(r["startDate"])).days
            if days <= 0:
                fail(rec, "reads", "A meter reading's dates are in the wrong order.", None, r["text"])
            else:
                daily.append(Decimal(abs(r["consumption"])) / days)
    if len(daily) > 1 and max(daily) > min(daily) * (1 + ODD_USE_LIMIT):
        fail(rec, "oddEstimate",
             f"Daily water use in one reading period ({max(daily):.1f} m³ a day) is more than "
             f"{ODD_USE_LIMIT:.0%} above another ({min(daily):.1f} m³ a day), and this bill uses an estimate. "
             "The estimate may be wrong.", f"{min(daily):.1f}", f"{max(daily):.1f}")


# ---------- small helpers ----------

def fail(rec, type_, description, expected, actual):
    add_issue(rec, type_, "review", description, none_or_str(expected), none_or_str(actual))


def same(rec, type_, description, expected, actual):
    if expected != actual:
        fail(rec, type_, f"{description} We expected {gbp(expected)}, but the bill shows {gbp(actual)}.",
             expected, actual)


def known(*values):
    return all(v is not None for v in values)


def pennies(value):
    """Round half-up to the penny (the way the bills round each line)."""
    return value.quantize(PENNY, rounding=ROUND_HALF_UP)


def gbp(value):
    if not isinstance(value, Decimal):
        return str(value)
    return f"-£{-value:,.2f}" if value < 0 else f"£{value:,.2f}"


def none_or_str(value):
    if value is None or isinstance(value, str):
        return value
    return [str(v) for v in value] if isinstance(value, list) else str(value)

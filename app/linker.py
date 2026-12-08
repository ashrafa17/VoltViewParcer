"""Links between documents, and monthly totals. Text rules only.

link(records) takes parsed and checked records, sets each one's ledgerPosition, adds linking
issues, and returns the monthly totals and the documents named but not uploaded.
Running it again on its own output gives the same answer (the server recalculates in Phase 6).
"""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from app.parser import add_issue, review_status

INVOICES = ("invoice", "replacement_invoice")
COUNTED = ("current", "adjustment")
# A problem with a bill's amounts, sign, pages, layout, number or billing period leaves its money out of the
# totals: it is shown as awaiting review instead. ("missingValue" covers a missing number or period.)
# A bill read by AI (Phase 8) is held back until the user approves it. Approving it lifts these, and only these.
AI_ISSUES = {"readByAi", "aiValueNotFound", "aiCreditNote"}
MONEY_OUT = {"pages", "missingValue", "missingAmount", "money", "vat", "sign", "balance", "period",
             "unknownLayout", "unreadableFile", "scan", "checkFailed"} | AI_ISSUES
# Usage is counted when the meter reading checks pass, even if the money is awaiting review.
# The only problems a user may accept a bill over (Phase 6b). It then counts at its page 1 amounts.
ACCEPTABLE = {"money", "vat", "balance"}
USAGE_OUT = {"pages", "missingValue", "reads", "period", "unknownLayout", "unreadableFile", "scan", "checkFailed"} | AI_ISSUES
# Issues the linker adds. They are removed before linking again.
LINKER_ISSUES = {"duplicate", "sameNumberDifferentFigures", "creditNotMatched", "partialCredit",
                 "cancelledByMissingCredit", "gap", "overlap", "readsDontCarryOver", "notCheckedAlone"}
# The figures compared to decide whether two files with the same number are the same document.
FIGURES = ("documentType", "supplierAccountNumber", "invoiceDate", "chargeStartDate", "chargeEndDate",
           "waterAmount", "wastewaterAmount", "sundryAmount", "netAmount", "vatAmount", "totalAmount")
MONEY = {"water": "waterAmount", "wastewater": "wastewaterAmount", "sundry": "sundryAmount",
         "net": "netAmount", "vat": "vatAmount", "total": "totalAmount"}
AI_MONEY = ("netAmount", "vatAmount", "totalAmount")   # all the AI reads; it doesn't split water from wastewater


def link(records, approved=()):
    """approved: bill numbers the user has accepted. Only those that qualify are counted (see can_accept)."""
    for rec in records:
        reset(rec)
    missing = {}   # number -> {"number", "namedBy", "month"}

    def note_missing(number, named_by, month=None):
        entry = missing.setdefault(number, {"number": number, "namedBy": [], "month": None})
        if named_by not in entry["namedBy"]:
            entry["namedBy"].append(named_by)
        entry["month"] = entry["month"] or month

    docs, ambiguous = find_duplicates(records)
    for rec in docs.values():
        rec["ledgerPosition"] = "current" if rec["documentType"] in INVOICES else "unresolved"

    for credit in [r for r in docs.values() if r["documentType"] == "credit_note"]:
        link_credit(credit, docs, ambiguous, note_missing)
    for replacement in [r for r in docs.values() if r["documentType"] == "replacement_invoice"]:
        link_replacement(replacement, docs, ambiguous, note_missing)

    for rec in records:
        for rel in rec["relatedDocuments"]:
            rel["inBatch"] = rel["number"] in docs or rel["number"] in ambiguous
            if rel["relation"] == "on_statement" and not rel["inBatch"]:
                note_missing(rel["number"], rec["invoiceNumber"] or rec["sourceFile"])
        if rec["ledgerPosition"] is None:   # no number: rejected file or unknown layout
            rec["ledgerPosition"] = "unresolved"
        if rec["ledgerPosition"] == "cancelled_out":
            # The bill was put right by a credit note, so an odd estimate is now just a note.
            for issue in rec["issues"]:
                if issue["type"] == "oddEstimate":
                    issue["severity"] = "note"

    check_continuity([r for r in docs.values() if r["ledgerPosition"] == "current"])
    for rec in records:
        # Worked out here every time: any approval sent in with a record is ignored.
        allowed = can_accept(rec)
        rec["approval"] = {"allowed": allowed, "approved": allowed and rec["invoiceNumber"] in approved}
    if len(records) == 1:
        add_issue(records[0], "notCheckedAlone", "note", "Not checked against other documents.")
    for rec in records:
        rec["reviewStatus"] = review_status(rec["issues"])

    months, messages = monthly_totals(records, list(missing.values()), alone=len(records) == 1)
    return {
        "documents": records,
        "months": months,
        "totals": {"total": sum((r["totalAmount"] for r in records if money_counted(r)), Decimal("0")),
                   "awaitingReview": sum((r["totalAmount"] for r in records if awaiting(r)), Decimal("0")),
                   "usage": sum(r["consumption"]["total"] for r in records if usage_counted(r))},
        "missingDocuments": sorted(missing.values(), key=lambda m: m["number"]),
        "messages": messages,
    }


def reset(rec):
    rec["ledgerPosition"] = None
    rec["issues"] = [i for i in rec["issues"] if i["type"] not in LINKER_ISSUES]
    for issue in rec["issues"]:
        if issue["type"] == "oddEstimate":
            issue["severity"] = "review"
    for rel in rec["relatedDocuments"]:
        rel["inBatch"] = None


def find_duplicates(records):
    """Same number and figures: count once. Same number, different figures: both unresolved."""
    by_number = defaultdict(list)
    for rec in records:
        if rec["invoiceNumber"]:
            # An AI bill never shares a group with a bill we read ourselves, so it can't knock one out.
            by_number[("ai", rec["invoiceNumber"]) if by_ai(rec) else rec["invoiceNumber"]].append(rec)
    docs, ambiguous = {}, set()
    for key, group in by_number.items():
        first = group[0]
        number = first["invoiceNumber"]
        if all(figures(r) == figures(first) for r in group[1:]):
            docs[key] = first
            for copy in group[1:]:
                copy["ledgerPosition"] = "duplicate"
                add_issue(copy, "duplicate", "note",
                          f"This is another copy of {number} ({first['sourceFile']}). It is counted once.")
        else:
            ambiguous.add(key)
            for rec in group:
                rec["ledgerPosition"] = "unresolved"
                add_issue(rec, "sameNumberDifferentFigures", "review",
                          f"More than one file has the number {number}, but their figures differ. "
                          "None of them is counted until you check which is right.",
                          None, [r["sourceFile"] for r in group])
    return docs, ambiguous


def link_credit(credit, docs, ambiguous, note_missing):
    number = credit["invoiceNumber"]
    month = month_label(credit)
    for rel in credit["relatedDocuments"]:
        if rel["relation"] == "replaced_by" and rel["number"] not in docs and rel["number"] not in ambiguous:
            note_missing(rel["number"], number, month)
    targets = [rel["number"] for rel in credit["relatedDocuments"] if rel["relation"] == "cancels"]
    if len(targets) != 1:
        unmatched(credit, "This credit note doesn't say which one invoice it cancels, so it isn't counted.")
        return
    target = targets[0]
    if target in ambiguous:
        unmatched(credit, f"This credit note cancels {target}, but more than one file has that number, "
                          "so it isn't counted.")
        return
    if target not in docs:
        note_missing(target, number, month)
        unmatched(credit, f"This credit note cancels {target}, which wasn't uploaded, so it isn't counted.")
        return
    invoice = docs[target]
    # A missing value is never a match: account, both period dates and both totals must be present.
    same_account = present(credit["supplierAccountNumber"]) and \
        credit["supplierAccountNumber"] == invoice["supplierAccountNumber"]
    same_period = present(*period(credit), *period(invoice)) and period(credit) == period(invoice)
    credit_total, invoice_total = credit["totalAmount"], invoice["totalAmount"]
    if invoice["documentType"] not in INVOICES or not (same_account and same_period) \
            or credit_total is None or invoice_total is None:
        unmatched(credit, f"This credit note names {target}, but its account, billing period or total doesn't "
                          "match or couldn't be read, so it isn't counted.")
        flag_invoice(invoice, number)
    elif credit_total == -invoice_total:
        credit["ledgerPosition"] = invoice["ledgerPosition"] = "cancelled_out"
    elif 0 < -credit_total < invoice_total:
        credit["ledgerPosition"] = "adjustment"
        add_issue(credit, "partialCredit", "review",
                  f"This credit note takes {gbp(-credit_total)} off {target} ({gbp(invoice_total)}), not the "
                  "whole amount. It is counted, but please check it.", str(-invoice_total), str(credit_total))
    else:
        unmatched(credit, f"This credit note's amount doesn't match {target}, so it isn't counted.",
                  str(-invoice_total), str(credit_total))
        flag_invoice(invoice, number)


def flag_invoice(invoice, credit_number):
    add_issue(invoice, "creditNotMatched", "review",
              f"Credit note {credit_number} names this bill but doesn't match it. Please check both with the supplier.")


def link_replacement(replacement, docs, ambiguous, note_missing):
    number, month = replacement["invoiceNumber"], month_label(replacement)
    rels = replacement["relatedDocuments"]
    originals = [r["number"] for r in rels if r["relation"] == "replaces"]
    credits = [r["number"] for r in rels if r["relation"] == "related_credit_note"]
    for original in originals:
        if original not in docs and original not in ambiguous:
            note_missing(original, number, month)
    for credit in credits:
        if credit in docs and docs[credit]["ledgerPosition"] != "cancelled_out":
            # The credit note is here but didn't cancel the original. This bill replaces the original,
            # so only this bill is counted; the original and the credit note wait for a check.
            for doc in [docs[credit]] + [docs[o] for o in originals if o in docs]:
                doc["ledgerPosition"] = "unresolved"
                add_issue(doc, "creditNotMatched", "review",
                          f"{number} replaces {', '.join(originals)} after credit note {credit}, but the credit "
                          "note doesn't match. Only the replacement is counted. Please check with the supplier.")
            continue
        if credit in docs or credit in ambiguous:
            continue
        note_missing(credit, number, month)
        for original in originals:
            if original in docs and docs[original]["ledgerPosition"] == "current":
                docs[original]["ledgerPosition"] = "cancelled_out"
                add_issue(docs[original], "cancelledByMissingCredit", "note",
                          f"{number} says this bill was cancelled by credit note {credit}, which wasn't "
                          "uploaded. This bill isn't counted.")


def unmatched(credit, description, expected=None, actual=None):
    credit["ledgerPosition"] = "unresolved"
    add_issue(credit, "creditNotMatched", "review", description, expected, actual)


def check_continuity(current):
    """Gaps, overlaps and reads that don't carry over, between current bills for the same supplier, account and meter."""
    by_supply = defaultdict(list)
    for rec in current:
        meters = {r["meterSerialNumber"] for r in rec["meterReadings"]}
        if rec["chargeStartDate"] and rec["chargeEndDate"] and len(meters) == 1:
            by_supply[(rec["supplierName"], rec["supplierAccountNumber"], meters.pop())].append(rec)
    for bills in by_supply.values():
        bills.sort(key=lambda r: r["chargeStartDate"])
        for before, after in zip(bills, bills[1:]):
            expected_start = date.fromisoformat(before["chargeEndDate"]) + timedelta(days=1)
            start = date.fromisoformat(after["chargeStartDate"])
            if start > expected_start:
                add_issue(after, "gap", "review",
                          f"There is a gap between {before['invoiceNumber']} (ends {uk(before['chargeEndDate'])}) and "
                          f"this bill (starts {uk(after['chargeStartDate'])}). A bill may be missing.",
                          str(expected_start), after["chargeStartDate"])
            elif start < expected_start:
                add_issue(after, "overlap", "review",
                          f"This bill's period overlaps {before['invoiceNumber']} (ends {uk(before['chargeEndDate'])}). "
                          "Some days may be charged twice.", str(expected_start), after["chargeStartDate"])
            closing = max(before["meterReadings"], key=lambda r: r["endDate"] or "")["endReading"]
            opening = min(after["meterReadings"], key=lambda r: r["startDate"] or "9")["startReading"]
            if closing != opening:
                add_issue(after, "readsDontCarryOver", "review",
                          f"This bill starts from meter reading {opening}, but {before['invoiceNumber']} "
                          f"ended at {closing}.", str(closing), str(opening))


def by_ai(rec):
    return rec["readMethod"] == "ai"


def money_counted(rec):
    return counts(rec, MONEY_OUT, [rec[field] for field in (AI_MONEY if by_ai(rec) else MONEY.values())])


def usage_counted(rec):
    # Only m³ is added up: usage in another unit is left out, and the month's note says so.
    return counts(rec, USAGE_OUT, [rec["consumption"]["total"]]) and rec["consumption"]["unit"] == "m3"


def can_accept(rec):
    """A current invoice whose page 1 adds up, kept out only by money, VAT or balance problems."""
    if by_ai(rec):
        return can_approve_ai(rec)
    money = [rec[field] for field in MONEY.values()]
    out = {i["type"] for i in rec["issues"] if i["type"] in MONEY_OUT and i["severity"] != "note"}
    return (rec["documentType"] in INVOICES and rec["layout"] is not None and rec["ledgerPosition"] == "current"
            and present(rec["invoiceNumber"], *period(rec), *money)
            and rec["waterAmount"] + rec["wastewaterAmount"] + rec["sundryAmount"] == rec["netAmount"]
            and rec["netAmount"] + rec["vatAmount"] == rec["totalAmount"]
            and bool(out) and out <= ACCEPTABLE)


def can_approve_ai(rec):
    """A current invoice read by AI with every value we need, net + VAT = total, and dates that make sense.
    Credit notes read by AI can't be approved in this version. A duplicate isn't current, so it can't either."""
    start, end = period(rec)
    net, vat, total = (rec[field] for field in AI_MONEY)
    other = {i["type"] for i in rec["issues"] if i["type"] in MONEY_OUT and i["severity"] != "note"} - AI_ISSUES
    return (rec["documentType"] == "invoice" and rec["ledgerPosition"] == "current" and not other
            and present(rec["supplierName"], rec["invoiceNumber"], start, end, net, vat, total)
            and net + vat == total and start <= end
            and (date.fromisoformat(end) - date.fromisoformat(start)).days <= 366
            and (rec["invoiceDate"] is None or rec["invoiceDate"] >= start))


def accepted(rec):
    return bool(rec.get("approval", {}).get("approved"))


def counts(rec, leave_out, values):
    # The checks flag a missing value, but records sent back to the server may have lost that flag.
    if accepted(rec):   # the user accepted the problems that let a bill be accepted, and only those
        leave_out = leave_out - ACCEPTABLE - AI_ISSUES
    return rec["ledgerPosition"] in COUNTED and present(*values) and not problems(rec, leave_out)


def awaiting(rec):
    """A bill we'd count but whose money needs review first: its page 1 total, shown separately.
    A bill read by AI isn't: its figures count in no total until the user approves them."""
    return (rec["ledgerPosition"] in COUNTED and not money_counted(rec) and rec["totalAmount"] is not None
            and not by_ai(rec))


def needs_review(rec):
    """Counted, but a person should look at it first: the month is Provisional (e.g. a missing date)."""
    return rec["ledgerPosition"] in COUNTED and rec["reviewStatus"] == "needs_review" and not accepted(rec)


def problems(rec, types):
    return [i["description"] for i in rec["issues"] if (types is None or i["type"] in types) and i["severity"] != "note"]


def why(rec, types=None):
    found = problems(rec, types) or ["A value we need couldn't be read."]
    more = len(found) - 1
    return found[0] + (f" (and {more} more problem{'s' if more > 1 else ''})" if more else "")


def monthly_totals(records, missing, alone=False):
    """Group by billing period (not issue date). A period across months gets both months in one row."""
    groups = defaultdict(list)
    messages = []
    for rec in records:
        if month_label(rec):
            groups[month_label(rec)].append(rec)
        elif rec["ledgerPosition"] != "duplicate":
            messages.append(f"{rec['sourceFile']} couldn't be placed in a month, so the totals may be incomplete.")
    for entry in missing:
        if entry["month"] is None:
            messages.append(f"{entry['number']} is named on {', '.join(entry['namedBy'])} but wasn't uploaded, and "
                            "we can't tell which month it belongs to, so the totals may be incomplete.")
    months = []
    for label, recs in sorted(groups.items(), key=lambda g: min(r["chargeStartDate"] for r in g[1])):
        start = min(r["chargeStartDate"] for r in recs)
        notes = []
        for r in recs:
            n = r["invoiceNumber"]
            if by_ai(r) and r["ledgerPosition"] in COUNTED and not accepted(r):
                notes.append(f"{n} read by AI, not approved: not counted")
            elif r["ledgerPosition"] in COUNTED and not money_counted(r):
                notes.append(f"{n} awaiting review: {why(r, MONEY_OUT)}")
            elif r["ledgerPosition"] in COUNTED and not usage_counted(r):
                # Usage that passes every check is left out only because of its unit.
                reason = f"the unit is {r['consumption']['unit'] or 'not shown'}, not m³" \
                    if counts(r, USAGE_OUT, [r["consumption"]["total"]]) else why(r, USAGE_OUT)
                notes.append(f"{n} {'read by AI, approved by user; ' if by_ai(r) else ''}usage left out: {reason}")
            elif by_ai(r):
                notes.append(f"{n} read by AI, approved by user")
            elif accepted(r):
                notes.append(f"{n} accepted by user at its page 1 total: {why(r, MONEY_OUT)}")
            elif needs_review(r):
                notes.append(f"{n} needs review: {why(r)}")
            elif r["ledgerPosition"] == "unresolved":
                notes.append(f"{n} not counted: unresolved")
            elif r["ledgerPosition"] == "cancelled_out":
                notes.append(f"{n} cancelled out")
            elif r["ledgerPosition"] == "adjustment":
                notes.append(f"{n} is a partial credit")
        missing_here = [m["number"] for m in missing if m["month"] == label]
        notes += [f"{n} is missing" for n in missing_here]
        if alone:
            notes.append("Not checked against other documents.")
        provisional = alone or missing_here or any(
            r["ledgerPosition"] == "unresolved" or (r["ledgerPosition"] in COUNTED and (
                not money_counted(r) or not usage_counted(r) or needs_review(r))) for r in recs)
        # Never show 0 for something we haven't confirmed: no confirmed bill means a blank (None).
        money = [r for r in recs if money_counted(r)]
        usage = [r["consumption"]["total"] for r in recs if usage_counted(r)]
        held = [r["totalAmount"] for r in recs if awaiting(r)]
        row = {"month": label, "periodStart": start, "usage": sum(usage) if usage else None}
        for key, field in MONEY.items():
            found = [r[field] for r in money if r[field] is not None]   # a bill read by AI has no water/wastewater split
            row[key] = sum(found, Decimal("0")) if found else None
        row["awaitingReview"] = sum(held, Decimal("0")) if held else None
        row.update({"documents": [r["invoiceNumber"] for r in recs if r["ledgerPosition"] != "duplicate"],
                    "state": "Provisional" if provisional else "Final", "note": "; ".join(notes)})
        months.append(row)
    return months, messages


def figures(rec):
    return [rec[f] for f in FIGURES] + [rec["consumption"]["total"]]


def present(*values):
    return all(v is not None for v in values)


def period(rec):
    return rec["chargeStartDate"], rec["chargeEndDate"]


def month_label(rec):
    if not (rec["chargeStartDate"] and rec["chargeEndDate"]):
        return None
    start, end = date.fromisoformat(rec["chargeStartDate"]), date.fromisoformat(rec["chargeEndDate"])
    if (start.year, start.month) == (end.year, end.month):
        return f"{start:%B %Y}"
    first = f"{start:%B}" if start.year == end.year else f"{start:%B %Y}"
    return f"{first} – {end:%B %Y}"


def uk(iso):
    return f"{date.fromisoformat(iso):%d/%m/%Y}"


def gbp(value):
    return f"£{value:,.2f}"

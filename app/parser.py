"""Turns one Unicorn Water PDF into a record (a dict).

Money is Decimal. A value that can't be read is None, never 0.
Every value read from a label keeps its page and exact source text in record["evidence"].
"""
import re
from datetime import datetime
from decimal import Decimal
from io import BytesIO
from pathlib import Path

import pdfplumber
from pdfminer.pdfdocument import PDFPasswordIncorrect

DATE = r"\d{2} [A-Z][a-z]+ \d{4}"          # 10 March 2025
SLASH_DATE = r"\d{2}/\d{2}/\d{4}"           # 10/03/2025
MONEY = r"(?:\d{1,3}(?:,\d{3})+|\d+)\.\d{2}"  # 1,152.89 or 1152.89; badly grouped commas don't match
NUMBER = r"\d+(?:\.\d+)?"                  # 2.472200, 163.4, 95.00; never "2.472.200"

# Page 1 summary labels -> record field. Matched as whole lines, capitals exactly as printed.
SUMMARY_LABELS = {
    "Your previous balance": "previousBalance",
    "Payments received": "paymentsReceived",
    "Credits and rebilled charges": "creditsAndRebills",
    "Balance brought forward": "balanceBroughtForward",
    "Water usage and charges": "waterAmount",
    "Waste usage and charges": "wastewaterAmount",
    "Sundry charges": "sundryAmount",
    "Total charge": "netAmount",       # net, before VAT
    "VAT": "vatAmount",
    "Total Charges": "totalAmount",    # includes VAT
    "Please pay": "amountToPay",
}

READ_TYPES = {"V": "actual", "E": "estimated"}
CHARGE_TYPES = {"R": "retail"}
VAT_RATES = {"Z": 0, "S": 20}
REPLACEMENT_LINE = "This document is an adjustment to your account, not a payment."
# Column headings inside the page 4 tables. Not data, and not part of a charge name ("(m3)" has a digit).
TABLE_HEADINGS = ("Number Size (mm)", "Volumetric Unit", "Charges Rate", "Fixed Charges Unit", "Rate of Units")

FOOTER = re.compile(r"Account (\d+) \| (Bill|Credit note) (\d+)")
PAGE_MARKER = re.compile(r"Page (\d+) of (\d+)")
METER_INFO_LINE = re.compile(rf"^(\d{{6,12}}) (\d+) (\d+) ({NUMBER})$")
READ_LINE = re.compile(
    rf"^(\d{{6,12}}) (\d+) ([A-Z]) ({SLASH_DATE}) (\d+) ([A-Z]) ({SLASH_DATE}) (-?\d+)$")
CHARGE_LINE = re.compile(
    rf"^(.+?)\s*\(([A-Z])\)\s*({NUMBER})\s+({NUMBER}) (M3|DAYS)\s+({MONEY})\s+([A-Z])\s+({MONEY})\s+({MONEY})$")
TOTALS_LINE = re.compile(rf"^({MONEY})( CR)? ({MONEY})( CR)? ({MONEY})( CR)?$")
# Other documents named on page 3, read after joining the lines (the wording wraps).
CANCELS = re.compile(r"cancels invoice (\d+) in full")
REPLACED_BY = re.compile(r"Replacement invoice (\d+)")
CANCELLED_BY = re.compile(r"Invoice (\d+) was cancelled by credit note (\d+)")
STATEMENT_LINE = re.compile(
    rf"^(Payment|Credit note|Replacement invoice) (\S+) ({MONEY})( CR)? ({SLASH_DATE})$")


def parse_file(path, data=None):
    """Read one PDF. Never raises for a bad file: it returns a rejected record instead.

    With data (an upload's bytes), the file is read from memory and path is only its name.
    """
    path = Path(path)
    rec = empty_record(path.name)
    try:
        with pdfplumber.open(BytesIO(data) if data is not None else path) as pdf:
            pages = [read_page(p, n) for n, p in enumerate(pdf.pages, 1)]
    except Exception as e:
        if is_password_error(e):
            return reject(rec, "This file is password-protected, so it could not be read. "
                               "Please upload a copy without a password.")
        return reject(rec, "This file could not be opened as a PDF. It may be damaged or not a PDF.")
    if not pages:
        return reject(rec, "This PDF has no pages.")

    try:
        for page in pages:
            if not page["full"].strip():
                rec["readMethod"] = None   # not all of it came from the text layer; OCR is Phase 8
                add_issue(rec, "scan", "review",
                          f"Page {page['number']} has no text. It may be a scanned image, so it could not be read.")

        read_record(rec, pages)

        if not layout_recognised(pages):
            rec["layout"] = None
            rec["documentType"] = "unknown"
            keep_as_suggestions(rec)
            add_issue(rec, "unknownLayout", "review",
                      "We don't recognise this bill's layout. Any values found are kept as suggestions only. "
                      "Please check it by hand.")
    except Exception:
        # One file must never stop the batch: anything unexpected rejects this file only, with no values.
        return reject(empty_record(path.name), "Something went wrong while reading this file, so none of "
                                               "its values were used. Please check it by hand.")

    rec["reviewStatus"] = review_status(rec["issues"])
    return rec


# ---------- reading pages ----------

def read_page(page, number):
    """Page text, plus the cropped columns (side-by-side columns mix when read whole).

    Every page is cropped, so the supplier header is still found when pages are out of order.
    """
    w, h = page.width, page.height
    crop = lambda x0, x1: page.crop((w * x0, 0, w * x1, h)).extract_text(x_tolerance=2) or ""
    return {"number": number, "full": page.extract_text(x_tolerance=2) or "",
            "left": crop(0, 0.63), "right": crop(0.63, 1), "main": crop(0, 0.745)}


def is_password_error(e):
    # pdfplumber wraps pdfminer's error, so look inside it too.
    return isinstance(e, PDFPasswordIncorrect) or any(isinstance(a, PDFPasswordIncorrect) for a in e.args)


def layout_recognised(pages):
    """Supplier header + footer on every page + 'Your meter information' section, all present."""
    header = any(first_line(p["left"]) == "UNICORN WATER" for p in pages)
    footers = all(FOOTER.search(p["full"]) for p in pages)
    meter_info = any("Your meter information" in lines(p["full"]) for p in pages)
    return header and footers and meter_info


def page_text(pages, number, part="full"):
    return pages[number - 1].get(part, "") if len(pages) >= number else ""


def lines(text):
    return [line.strip() for line in text.splitlines()]


def first_line(text):
    found = [line for line in lines(text) if line]
    return found[0] if found else None


# ---------- building the record ----------

def read_record(rec, pages):
    left, right = page_text(pages, 1, "left"), page_text(pages, 1, "right")
    page3, page4 = page_text(pages, 3), page_text(pages, 4, "main")

    header = pick(rec, "invoiceNumber", right, 1, r"^(Bill number|Credit note) ?(\d+)$",
                  lambda m: (m.group(1), m.group(2)), show=lambda v: v[1])
    if header:
        kind, rec["invoiceNumber"] = header
        if kind == "Credit note":
            rec["documentType"] = "credit_note"
        elif REPLACEMENT_LINE in lines(page3):
            rec["documentType"] = "replacement_invoice"
        else:
            rec["documentType"] = "invoice"
    credit = rec["documentType"] == "credit_note"

    # " ?": the text layer sometimes drops the space between a label and its value.
    rec["supplierAccountNumber"] = pick(rec, "supplierAccountNumber", right, 1, r"^Account Number ?(\d+)$")
    rec["invoiceDate"] = pick(rec, "invoiceDate", right, 1, rf"^Bill Date / Tax Point ?({DATE})$",
                              lambda m: to_date(m.group(1)))
    # "due by" and its date may sit on two lines, so no ^...$ here.
    rec["dueDate"] = pick(rec, "dueDate", right, 1, rf"due by\s*({DATE})", lambda m: to_date(m.group(1)))
    period = pick(rec, "chargePeriod", left, 1, rf"^For the period ?({DATE}) - ({DATE})$",
                  lambda m: both(to_date(m.group(1)), to_date(m.group(2))), show=" to ".join)
    if period:
        rec["chargeStartDate"], rec["chargeEndDate"] = period

    for label, field in SUMMARY_LABELS.items():
        rec[field] = pick(rec, field, left, 1, rf"^{re.escape(label)} ?£?({MONEY})( CR)?$",
                          lambda m: to_money(m.group(1), m.group(2)))
        if rec[field] is None:
            # The label is there but its amount isn't a well-formed one (e.g. "£9,53.65"): flag, don't guess.
            for line in lines(left):
                if re.match(rf"{re.escape(label)} ?[£\d]", line) and field not in rec["evidence"]:
                    add_issue(rec, "unreadableValue", "review",
                              f"'{label}' is on the bill but its amount couldn't be read, so it was left empty.",
                              None, line)

    if first_line(left) == "UNICORN WATER":
        rec["supplierName"] = "Unicorn Water"
        filled = [line for line in lines(left) if line]
        name = filled[1] if len(filled) > 1 else None   # the line under the supplier header
        rec["customerName"] = name
        if name:
            rec["evidence"]["customerName"] = {"page": 1, "text": name, "value": name}

    rec["siteAddress"] = pick(rec, "siteAddress", page4, 4, r"^SPID Address: (.+)$")
    water_spid = pick(rec, "waterSpid", page4, 4, r"^Water SPID: (\S+)$")
    waste_spid = pick(rec, "wastewaterSpid", page4, 4, r"^Wastewater SPID: (\S+)$")

    meters, totals = read_page4(rec, page4, 4, credit)
    return_to_sewer = {m["returnToSewerPercent"] for m in meters}
    if water_spid:
        rec["supplyPoints"].append({"supplyType": "water", "spid": water_spid})
    if waste_spid:
        rec["supplyPoints"].append({"supplyType": "wastewater", "spid": waste_spid,
                                    "returnToSewerPercent": return_to_sewer.pop() if len(return_to_sewer) == 1 else None})
    if meters:
        rec["consumption"] = {
            "total": sum(m["consumption"] for m in meters) * (-1 if credit else 1),
            "unit": "m3",
            "hasEstimate": any("estimated" in (r["startType"], r["endType"]) for r in rec["meterReadings"]),
        }
        rec["evidence"]["consumption"] = {"page": 4, "text": " / ".join(m["text"] for m in meters),
                                          "value": rec["consumption"]["total"]}
    for key, value, text in totals:
        rec["evidence"][key] = {"page": 4, "text": text, "value": value}

    # Kept in evidence only: the checks compare it with the page 1 period.
    pick(rec, "page4ChargePeriod", page4, 4,
         rf"^Invoice Period: From ({SLASH_DATE}) to ({SLASH_DATE})$",
         lambda m: both(slash_date(m.group(1)), slash_date(m.group(2))), show=" to ".join)
    read_statement(rec, page3, 3)
    read_page_facts(rec, pages)


def read_page_facts(rec, pages):
    """Footer and 'Page N of M' of every page, kept in evidence so the checks can test page order."""
    for page in pages:
        n = page["number"]
        if m := FOOTER.search(page["full"]):
            rec["evidence"][f"footerPage{n}"] = {
                "page": n, "text": m.group(0),
                "value": {"account": m.group(1), "kind": m.group(2), "number": m.group(3)}}
        if m := PAGE_MARKER.search(page["full"]):
            rec["evidence"][f"pageMarkerPage{n}"] = {
                "page": n, "text": m.group(0), "value": [int(m.group(1)), int(m.group(2))]}


def read_page4(rec, text, page, credit):
    """Meter info, reads, charges and totals. Any line with a number we don't recognise raises an issue."""
    sign = -1 if credit else 1   # page 4 prints credit note lines without "CR"
    meters, totals = [], []
    section, last_charge = None, None
    for line in filter(None, lines(text)):
        if line == "Your meter information":
            section = "meter"
        elif line == "Your readings":
            section = "reads"
        elif line in ("Your charges", "Your credited charges"):
            section = "charges"
        elif line in ("Bill totals", "Credit totals"):
            section = "totals"
        elif section is None:
            continue
        elif section == "meter" and (m := METER_INFO_LINE.match(line)):
            meters.append({"meter": m.group(1), "consumption": int(m.group(3)),
                           "returnToSewerPercent": Decimal(m.group(4)), "text": line})
        elif section == "reads" and (m := READ_LINE.match(line)):
            rec["meterReadings"].append({
                "meterSerialNumber": m.group(1),
                "startDate": slash_date(m.group(4)), "startReading": int(m.group(2)),
                "startType": READ_TYPES.get(m.group(3), m.group(3)),
                "endDate": slash_date(m.group(7)), "endReading": int(m.group(5)),
                "endType": READ_TYPES.get(m.group(6), m.group(6)),
                "consumption": int(m.group(8)) * sign, "page": page, "text": line,
            })
        elif section == "charges" and (m := CHARGE_LINE.match(line)):
            last_charge = charge(rec, m, line, page, sign)
            rec["charges"].append(last_charge)
        elif line.startswith(TABLE_HEADINGS):
            last_charge = None
        elif section == "charges" and last_charge and not has_digit(line):
            # The end of a long charge name wraps onto the next line ("Volumetric", "Metering").
            last_charge["description"] += " " + line
        elif section == "totals" and (m := TOTALS_LINE.match(line)):
            totals = [("page4NetAmount", to_money(m.group(1), m.group(2)), line),
                      ("page4VatAmount", to_money(m.group(3), m.group(4)), line),
                      ("page4TotalAmount", to_money(m.group(5), m.group(6)), line)]
            section = None   # the footer comes after the totals
        elif has_digit(line):
            add_issue(rec, "unrecognisedLine", "review",
                      f"A line on page {page} has numbers we don't recognise, so it may be a charge "
                      f"or reading we have missed: \"{line}\"", None, line)
    return meters, totals


def charge(rec, m, line, page, sign):
    name = m.group(1)
    category = "wastewater" if "Sewerage" in name else "water" if "Water" in name else None
    if category is None:
        add_issue(rec, "unknownChargeType", "review",
                  f"A charge on page {page} is not a water or sewerage charge we know: \"{line}\"", None, line)
    return {
        "category": category, "description": name,
        "chargeType": CHARGE_TYPES.get(m.group(2), m.group(2)),
        "quantity": Decimal(m.group(4)) * sign, "unit": m.group(5).lower(),
        "rate": Decimal(m.group(3)),
        "netAmount": to_money(m.group(6)) * sign,
        "vatCode": m.group(7), "vatRate": VAT_RATES.get(m.group(7)),
        "vatAmount": to_money(m.group(8)) * sign,
        "totalAmount": to_money(m.group(9)) * sign,
        "page": page, "text": line,
    }


def read_statement(rec, text, page):
    """Statement lines, and the other documents page 3 names. The linker decides what they mean."""
    prose = []
    for line in lines(text):
        if m := STATEMENT_LINE.match(line):
            rec["statementLines"].append({
                "type": m.group(1), "reference": m.group(2),
                "amount": to_money(m.group(3), m.group(4)), "date": slash_date(m.group(5)),
                "page": page, "text": line,
            })
            if m.group(1) != "Payment":   # a payment's reference is a date, not a document
                relate(rec, "on_statement", m.group(2), page, line)
        else:
            prose.append(line)
    joined = " ".join(filter(None, prose))
    for m in CANCELS.finditer(joined):
        relate(rec, "cancels", m.group(1), page, m.group(0))
    for m in REPLACED_BY.finditer(joined):
        relate(rec, "replaced_by", m.group(1), page, m.group(0))
    for m in CANCELLED_BY.finditer(joined):
        relate(rec, "replaces", m.group(1), page, m.group(0))
        relate(rec, "related_credit_note", m.group(2), page, m.group(0), note=f"cancels {m.group(1)}")


def relate(rec, relation, number, page, text, note=None):
    link = {"relation": relation, "number": number, "inBatch": None, "page": page, "text": text}
    if note:
        link["note"] = note
    if not any(r["relation"] == relation and r["number"] == number for r in rec["relatedDocuments"]):
        rec["relatedDocuments"].append(link)


# ---------- small helpers ----------

def pick(rec, field, text, page, pattern, convert=lambda m: m.group(1), show=None):
    """Find a labelled value. Two different values = conflict, left empty. Keeps page and source text."""
    found = {}
    for m in re.finditer(pattern, text, re.MULTILINE):
        found.setdefault(convert(m), " ".join(m.group(0).split()))
    if len(found) > 1:
        add_issue(rec, "conflict", "review",
                  f"The bill shows '{field}' more than once with different values, so it was left empty.",
                  None, list(found.values()))
        return None
    if not found:
        return None
    value, source = next(iter(found.items()))
    if value is None:
        add_issue(rec, "unreadableValue", "review",
                  f"'{field}' was found but could not be read, so it was left empty.", None, source)
        return None
    rec["evidence"][field] = {"page": page, "text": source, "value": show(value) if show else value}
    return value


def to_money(amount, cr=None):
    value = Decimal(amount.replace(",", ""))
    return -value if cr else value


def to_date(text):
    try:
        return datetime.strptime(text, "%d %B %Y").date().isoformat()
    except ValueError:
        return None


def slash_date(text):
    try:
        return datetime.strptime(text, "%d/%m/%Y").date().isoformat()
    except ValueError:
        return None


def both(a, b):
    return (a, b) if a and b else None


def has_digit(text):
    return any(c.isdigit() for c in text)


def add_issue(rec, type_, severity, description, expected=None, actual=None):
    rec["issues"].append({"type": type_, "severity": severity, "description": description,
                          "expected": expected, "actual": actual})


def review_status(issues):
    severities = {i["severity"] for i in issues}
    if "reject" in severities:
        return "rejected"
    if "review" in severities:
        return "needs_review"
    return "ok_with_notes" if severities else "ok"


def keep_as_suggestions(rec):
    """Unknown layout: nothing is trusted. Values stay in evidence, marked as suggestions only."""
    for source in rec["evidence"].values():
        source["suggested"] = True
    keep = {"sourceFile", "readMethod", "layout", "documentType", "issues", "evidence"}
    for key, value in empty_record(rec["sourceFile"]).items():
        if key not in keep:
            rec[key] = value


def reject(rec, message):
    rec["readMethod"] = None
    rec["layout"] = None
    add_issue(rec, "unreadableFile", "reject", message)
    rec["reviewStatus"] = "rejected"
    return rec


def empty_record(source_file):
    return {
        "schemaVersion": "1.0", "sourceFile": source_file, "readMethod": "text_layer",
        "layout": "unicorn_water_v1", "documentType": "unknown", "reviewStatus": None,
        "ledgerPosition": None,  # set by the linker in Phase 4
        "supplierName": None, "customerName": None, "supplierAccountNumber": None, "siteAddress": None,
        "invoiceNumber": None, "invoiceDate": None, "dueDate": None,
        "chargeStartDate": None, "chargeEndDate": None, "currency": "GBP",
        "waterAmount": None, "wastewaterAmount": None, "sundryAmount": None,
        "netAmount": None, "vatAmount": None, "totalAmount": None,
        "previousBalance": None, "paymentsReceived": None, "creditsAndRebills": None,
        "balanceBroughtForward": None, "amountToPay": None,
        "consumption": {"total": None, "unit": "m3", "hasEstimate": None},
        "relatedDocuments": [],  # set by the linker in Phase 4
        "supplyPoints": [], "meterReadings": [], "charges": [], "statementLines": [],
        "issues": [], "evidence": {},
    }

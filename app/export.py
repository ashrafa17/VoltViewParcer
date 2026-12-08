"""Linked records + mapping -> Excel file (bytes).

Tab names, column names, their order and the column presets all come from the mapping file.
This code only knows each column by its field key (for example "periodFrom").
"""
import json
import re
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from io import BytesIO
from pathlib import Path

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.utils import get_column_letter

from app.linker import month_label

MAPPING = Path(__file__).resolve().parent.parent / "mappings" / "cloudberry.json"

WORDS = {
    "invoice": "Invoice", "replacement_invoice": "Replacement invoice", "credit_note": "Credit note",
    "unknown": "Unknown", "ok": "OK", "ok_with_notes": "OK, with notes", "needs_review": "Needs review",
    "rejected": "Rejected", "current": "Current", "adjustment": "Adjustment", "cancelled_out": "Cancelled out",
    "unresolved": "Unresolved", "duplicate": "Duplicate", "actual": "Actual", "estimated": "Estimated",
    "water": "Water", "wastewater": "Wastewater", "m3": "m³", "days": "days",
    "text_layer": "Text in the PDF", "ocr": "Scan (OCR)",
    "cancels": "Cancels", "replaced_by": "Replaced by", "replaces": "Replaces",
    "related_credit_note": "Cancelled by credit note", "on_statement": "On statement",
}
# What Hannah should do about each kind of problem.
ADVICE = {
    "unreadableFile": "Upload a readable copy of this file.",
    "unknownLayout": "Check this document by hand. It isn't a layout we can read.",
    "scan": "Check this page against the original, or upload a copy with text.",
    "pages": "Upload the complete document with its pages in order.",
    "missingValue": "Check this value against the original bill.",
    "missingDate": "Check this date against the original bill. The amounts are counted.",
    "missingAmount": "Check this amount against the original bill.",
    "creditNotMatched": "Upload the invoice this credit note cancels, or check it with the supplier.",
    "partialCredit": "Check the credit with the supplier.",
    "sameNumberDifferentFigures": "Keep the right copy and remove the other, then upload again.",
    "gap": "Upload the missing bill, if you have it.",
    "readsDontCarryOver": "Check the meter readings with the supplier.",
    "oddEstimate": "Ask the supplier for an actual reading.",
    "missingDocument": "Upload this document, if you have it.",
}
DEFAULT_ADVICE = "Check this against the original bill and ask the supplier if it is wrong."
FORMATS = {"rate": "0.000000", "perDay": "0.00", "returnToSewer": "0.00", "quantity": "General",
           "openingRead": "0", "closingRead": "0", "page": "0"}
TYPE_ORDER = {"invoice": 0, "credit_note": 1, "replacement_invoice": 2}


def to_json(value):
    """JSON text with money as plain numbers. Read it back with json.loads(text, parse_float=Decimal)."""
    return json.dumps(numbers(value), ensure_ascii=False)


def numbers(value):
    if isinstance(value, Decimal):
        number = float(value)
        if Decimal(repr(number)) != value:   # never write a number that reads back as a different amount
            raise ValueError(f"{value} can't be written exactly as a JSON number")
        return number
    if isinstance(value, dict):
        return {k: numbers(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [numbers(v) for v in value]
    return value


def to_excel(result, columns=None, mapping_path=MAPPING):
    """result is what linker.link returns. columns: field keys for 'All documents' (locked ones are always added)."""
    mapping = json.loads(Path(mapping_path).read_text(encoding="utf-8"))
    docs = in_order(result["documents"])
    field_names = next(t for t in mapping["tabs"] if t["key"] == "sources")["fieldNames"]
    rows = {
        "monthly": monthly_rows(result),
        "documents": [document_row(r) for r in docs],
        "charges": [charge_row(r, c) for r in docs for c in r["charges"]],
        "reads": [read_row(r, m) for r in docs for m in r["meterReadings"]],
        "review": review_rows(docs, result["missingDocuments"]),
        "sources": [source_row(r, key, ev, field_names) for r in docs for key, ev in r["evidence"].items()],
    }
    wb = Workbook()
    wb.remove(wb.active)
    for tab in mapping["tabs"]:
        write_tab(wb, tab, rows[tab["key"]], chosen_fields(tab, columns if tab.get("locked") else None))
    out = BytesIO()
    wb.save(out)
    return out.getvalue()


def in_order(docs):
    """All documents' row order: by billing period, so related documents sit together."""
    return sorted(docs, key=lambda r: (r["chargeStartDate"] or "9999", r["invoiceDate"] or "",
                                       TYPE_ORDER.get(r["documentType"], 9), r["invoiceNumber"] or "", r["sourceFile"]))


def columns_info(mapping_path=MAPPING):
    """The All documents columns for the page's column picker: locked ones, groups and presets."""
    tabs = json.loads(Path(mapping_path).read_text(encoding="utf-8"))["tabs"]
    tab = next(t for t in tabs if t["key"] == "documents")
    header = {c["field"]: c["header"] for c in tab["columns"]}
    essentials = set(tab["presets"][tab["defaultPreset"]])
    return {
        "locked": [{"field": f, "header": header[f]} for f in tab["locked"]],
        "groups": [{"name": g["name"], "columns": [{"field": f, "header": header[f], "essentials": f in essentials}
                                                   for f in g["fields"]]} for g in tab["groups"]],
        "presets": tab["presets"], "default": tab["defaultPreset"],
        "order": [c["field"] for c in tab["columns"]],   # the spreadsheet's column order
    }


def preview_row(result):
    """The first All documents row as text, built by the same code as the spreadsheet."""
    docs = in_order(result["documents"])
    return {k: as_text(v) for k, v in document_row(docs[0]).items()} if docs else {}


def as_text(value):
    if value is None:
        return None
    if isinstance(value, date):
        return f"{value:%d/%m/%Y}"
    if isinstance(value, Decimal):
        return f"{value:,.2f}"
    if isinstance(value, int) and not isinstance(value, bool):
        return f"{value:,}"   # the spreadsheet's #,##0
    return str(value)


def chosen_fields(tab, columns):
    every = [c["field"] for c in tab["columns"]]
    if "locked" not in tab:
        return set(every)
    extra = tab["presets"][tab["defaultPreset"]] if columns is None else columns
    unknown = set(extra) - set(every)
    if unknown:
        raise ValueError(f"Unknown columns: {', '.join(sorted(unknown))}")
    return set(tab["locked"]) | set(extra)   # locked columns are always added back


# ---------- rows, keyed by field ----------

def monthly_rows(result):
    return [dict(m, documents=", ".join(m["documents"])) for m in result["months"]]


def document_row(r):
    spids = {p["supplyType"]: p for p in r["supplyPoints"]}
    estimated = r["consumption"]["hasEstimate"]
    return {
        "number": r["invoiceNumber"], "type": word(r["documentType"]),
        "periodFrom": day(r["chargeStartDate"]), "periodTo": day(r["chargeEndDate"]),
        "reviewStatus": word(r["reviewStatus"]), "ledgerPosition": word(r["ledgerPosition"]),
        "total": r["totalAmount"], "issueDate": day(r["invoiceDate"]), "dueDate": day(r["dueDate"]),
        "site": r["siteAddress"], "usage": r["consumption"]["total"],
        "estimated": None if estimated is None else ("Yes" if estimated else "No"),
        "net": r["netAmount"], "vat": r["vatAmount"],
        "related": "; ".join(f"{word(rel['relation'])} {rel['number']}" + ("" if rel["inBatch"] else " (not uploaded)")
                             for rel in r["relatedDocuments"]),
        "file": r["sourceFile"], "supplier": r["supplierName"], "account": r["supplierAccountNumber"],
        "waterSpid": spids.get("water", {}).get("spid"), "wastewaterSpid": spids.get("wastewater", {}).get("spid"),
        "meter": ", ".join(sorted({m["meterSerialNumber"] for m in r["meterReadings"]})),
        "water": r["waterAmount"], "wastewater": r["wastewaterAmount"], "sundry": r["sundryAmount"],
        "previousBalance": r["previousBalance"], "payments": r["paymentsReceived"],
        "credits": r["creditsAndRebills"], "broughtForward": r["balanceBroughtForward"],
        "amountToPay": r["amountToPay"], "returnToSewer": spids.get("wastewater", {}).get("returnToSewerPercent"),
        "readMethod": read_method(r),
    }


def read_method(r):
    if r["readMethod"] != "ai":
        return word(r["readMethod"])
    return "Read by AI, approved by user" if r.get("approval", {}).get("approved") else "Read by AI, not approved"


def charge_row(r, c):
    return {
        "number": r["invoiceNumber"], "month": month_label(r), "service": word(c["category"]),
        "description": c["description"], "quantity": c["quantity"], "unit": word(c["unit"]), "rate": c["rate"],
        "net": c["netAmount"], "vatCode": c["vatCode"], "vat": c["vatAmount"], "total": c["totalAmount"],
        "ledgerPosition": word(r["ledgerPosition"]), "page": c["page"], "source": c["text"],
    }


def read_row(r, m):
    days = (date.fromisoformat(m["endDate"]) - date.fromisoformat(m["startDate"])).days \
        if m["startDate"] and m["endDate"] else 0
    return {
        "number": r["invoiceNumber"], "meter": m["meterSerialNumber"],
        "from": day(m["startDate"]), "openingRead": m["startReading"], "openingType": word(m["startType"]),
        "to": day(m["endDate"]), "closingRead": m["endReading"], "closingType": word(m["endType"]),
        "usage": m["consumption"],
        "perDay": (Decimal(m["consumption"]) / days).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if days > 0 else None,
        "ledgerPosition": word(r["ledgerPosition"]), "page": m["page"], "source": m["text"],
    }


def review_rows(docs, missing):
    rows = [{"number": r["invoiceNumber"], "file": r["sourceFile"], "wrong": i["description"],
             "onBill": shown(i["actual"]), "expected": shown(i["expected"]),
             "todo": ADVICE.get(i["type"], DEFAULT_ADVICE),
             "outcome": "Accepted by user" if r.get("approval", {}).get("approved") else "Open"}
            for r in docs for i in r["issues"] if i["severity"] in ("review", "reject")]
    for m in missing:
        when = f"It belongs to {m['month']}." if m["month"] else \
            "We can't tell which month it belongs to, so the totals may be incomplete."
        rows.append({"number": m["number"], "wrong": f"Named on {', '.join(m['namedBy'])} but not uploaded. {when}",
                     "todo": ADVICE["missingDocument"], "outcome": "Open"})
    return rows or [{"number": "Nothing to review"}]


def source_row(r, key, ev, field_names):
    page = re.fullmatch(r"(footer|pageMarker)Page(\d+)", key)
    name = f"{field_names[page.group(1)]}, page {page.group(2)}" if page else field_names.get(key, key)
    return {"number": r["invoiceNumber"], "field": name,
            "value": ev["value"] if isinstance(ev["value"], (Decimal, int)) else shown(ev["value"]),
            "page": ev["page"], "source": ev["text"]}


# ---------- writing ----------

def write_tab(wb, tab, rows, fields):
    ws = wb.create_sheet(tab["name"])
    columns = [c for c in tab["columns"] if c["field"] in fields]
    ws.append([c["header"] for c in columns])
    for row_number, row in enumerate(rows, 2):
        for col_number, column in enumerate(columns, 1):
            put(ws.cell(row=row_number, column=col_number), row.get(column["field"]), column["field"])
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    for col_number, column in enumerate(columns, 1):
        longest = max([len(column["header"])] + [len(str(row.get(column["field"]) or "")) for row in rows])
        ws.column_dimensions[get_column_letter(col_number)].width = min(max(longest + 2, 10), 60)


def put(cell, value, field):
    if value is None:
        return
    if isinstance(value, str):
        cell.value = ILLEGAL_CHARACTERS_RE.sub("", value)
        cell.data_type = "s"        # PDF text starting with "=" must never become a formula
        cell.number_format = "@"    # keeps numbers like 20010472004 as text
    elif isinstance(value, date):
        cell.value = value
        cell.number_format = "dd/mm/yyyy"
    elif isinstance(value, Decimal):
        cell.value = value
        cell.number_format = FORMATS.get(field, "#,##0.00")
    else:
        cell.value = value
        cell.number_format = FORMATS.get(field, "#,##0")


def word(value):
    return WORDS.get(value, value) if value else None


def day(iso):
    return date.fromisoformat(iso) if iso else None


def shown(value):
    if value is None:
        return None
    if isinstance(value, dict):
        return ", ".join(f"{k} {v}" for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return ", ".join(str(v) for v in value)
    return str(value)

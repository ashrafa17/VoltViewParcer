# Decisions

## Progress

- Done: Phase 1 (setup). The libraries are installed, the expected-values table is turned into tests, and the 10 bill tests fail as planned because the parser is a stub.
- Done: Phase 2 (read the bills). `app/parser.py` reads all 10 design bills; all 10 match the expected-values table. 23 tests pass.
- Next: Phase 3 (check each bill).
- Not started: Phases 3 to 8.

## Output

- Phase 1: the tests compare money as `Decimal(str(value))`, so the record can hold money as Decimal or as a JSON number and the test still compares it exactly to the penny.
- Phase 1: the meter reads in the expected-values table (for example `14857E 15029V 15076V`) are checked as the opening read of the first read period followed by the closing read of each period. V means `actual` and E means `estimated`, the same as in `example_record.json`.
- Phase 2: money is held as `Decimal` in the record, with a minus sign for "CR". Turning it into JSON numbers is left to the endpoint (Phase 6).
- Phase 2: each evidence entry has `page`, `text` (the exact source line, whitespace joined into single spaces) and `value`. `value` is extra to `example_record.json`, and the Sources tab in Phase 4b needs it.
- Phase 2: the page 4 bill totals (net, VAT, gross) are kept in evidence as `page4NetAmount`, `page4VatAmount` and `page4TotalAmount`, so Phase 3 can compare them with page 1.
- Phase 2: `ledgerPosition` is `null` and `relatedDocuments` is empty until the linker (Phase 4) fills them. The `estimatedRead` note in the example comes from the checks (Phase 3).
- Phase 2: `consumption.total` comes from the "Chargeable Water Consumption" column of "Your meter information". The per-read figures are kept separately, so Phase 3 can check that they add up.

## Approach

- Phase 1: Python 3.12.7 in a virtual environment (`.venv`). The libraries are pinned in `requirements.txt`: pdfplumber, openpyxl, fastapi, python-multipart, uvicorn and pytest. No Node or npm packages, because the stack is Python only.
- Phase 1: commands call `.venv\Scripts\python.exe` directly instead of activating the environment. Activation runs a PowerShell script, which this machine's execution policy blocks, and the policy was not changed.
- Phase 1: `app/parser.py` is a stub with `parse_file(path)`, so the tests are collected and each one fails on its own, instead of the whole run stopping on an import error.
- Phase 1: there is one test per bill (10), and each test checks every column of the table plus the facts shared by all 10 bills: VAT 0.00, net = total, account 7042861 and meter 980764231.
- Phase 2: the document type comes from the page 1 header line (`Bill number N` or `Credit note N`). A bill is a replacement only if page 3 has the exact line "This document is an adjustment to your account, not a payment." No keyword search over the whole document.
- Phase 2: the layout counts as Unicorn Water only if the first line of page 1 (left) is `UNICORN WATER`, every page has the footer `Account N | Bill/Credit note N`, and a page has the line `Your meter information`.
- Phase 2: every label value goes through one helper. It collects all matches; if they differ it records a `conflict` issue and leaves the value empty. A match it cannot convert (for example a bad date) gives an `unreadableValue` issue and stays empty.
- Phase 2: page 4 is read line by line in sections (meter information, readings, charges, totals). In those sections any line that contains a digit and isn't a known row or column heading raises an `unrecognisedLine` issue.
- Phase 2: a charge name containing "Sewerage" is wastewater and one containing "Water" is water. Any other name is kept, with its amounts, and raises an `unknownChargeType` issue.
- Phase 2: `parse_file` never raises for a bad file. It returns a `rejected` record with a plain message, so a batch carries on past it.

## Edge cases

- Phase 1: the credit note's reads are expected as the same positive meter numbers as 003, while its usage (-281) and money are negative.
- Phase 1: the period ends the day before the last read date (for example 28 Feb against a read on 01 Mar). The tests expect the period dates, not the read dates.
- Phase 2: the credit note has no "Please pay" line (it says "Credit total"), so its `amountToPay` is `null`. It also has no due date, so `dueDate` is `null`.
- Phase 2: page 4 of the credit note prints its lines without "CR", so the parser makes the charge money, the quantity and the per-read usage negative. Meter readings stay positive.
- Phase 2: the column heading "Number Size (mm) (m3) (%)" contains a digit ("m3"). The known headings are listed by name so they are not flagged.
- Phase 2: blank lines are skipped on page 4. One blank line after a wrapped charge name had added a trailing space to the description; a test caught it.
- Phase 2: an unknown layout keeps each label match in `evidence` with `suggested: true`. All record fields are left empty, including reads and charges.
- Phase 2: a page with no text raises a `scan` issue (review). The OCR itself is Phase 8.

## Trade-offs

- Phase 1: the totals line (£9,212.63 and 2,105 m³) is only checked against the table for now, as a check that the table is consistent. Testing totals that count only `current` documents needs the linker, so that test comes in Phase 4.
- Phase 1: `bills/blind/` was not opened. Only its folder name was seen when `bills/` was listed.
- Phase 2: `customerName` is the line under `UNICORN WATER` on page 1. It is read by position, not by a label, because the bill has no label for it.
- Phase 2: any line in the charges table that has no digit and isn't a heading is joined onto the charge before it. That covers the wrapped "Volumetric"/"Metering". A new heading with no numbers would also be joined onto the previous charge's name. It would show up as an odd name, and no money would be lost.
- Phase 2: the password test fakes pdfplumber's password error instead of using a real locked PDF, because none of the installed libraries can write one. The broken-file and blank-page tests use real files (a hand-written minimal PDF).
- Phase 2: no checks are made on page order, page count or missing values yet. Those are Phase 3.

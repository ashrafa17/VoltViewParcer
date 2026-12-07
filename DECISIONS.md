# Decisions

## Progress

- Done: Phase 1 (setup). The libraries are installed, the expected-values table is turned into tests, and the 10 bill tests fail as planned because the parser is a stub.
- Next: Phase 2 (read the bills). Build `app/parser.py` from the 10 PDFs in `bills/design/` until the 10 bill tests pass.
- Not started: Phases 2 to 8.

## Output

- Phase 1: the tests compare money as `Decimal(str(value))`, so the record can hold money as Decimal or as a JSON number and the test still compares it exactly to the penny.
- Phase 1: the meter reads in the expected-values table (for example `14857E 15029V 15076V`) are checked as the opening read of the first read period followed by the closing read of each period. V means `actual` and E means `estimated`, the same as in `example_record.json`.

## Approach

- Phase 1: Python 3.12.7 in a virtual environment (`.venv`). The libraries are pinned in `requirements.txt`: pdfplumber, openpyxl, fastapi, python-multipart, uvicorn and pytest. No Node or npm packages, because the stack is Python only.
- Phase 1: commands call `.venv\Scripts\python.exe` directly instead of activating the environment. Activation runs a PowerShell script, which this machine's execution policy blocks, and the policy was not changed.
- Phase 1: `app/parser.py` is a stub with `parse_file(path)`, so the tests are collected and each one fails on its own, instead of the whole run stopping on an import error.
- Phase 1: there is one test per bill (10), and each test checks every column of the table plus the facts shared by all 10 bills: VAT 0.00, net = total, account 7042861 and meter 980764231.

## Edge cases

- Phase 1: the credit note's reads are expected as the same positive meter numbers as 003, while its usage (-281) and money are negative.
- Phase 1: the period ends the day before the last read date (for example 28 Feb against a read on 01 Mar). The tests expect the period dates, not the read dates.

## Trade-offs

- Phase 1: the totals line (£9,212.63 and 2,105 m³) is only checked against the table for now, as a check that the table is consistent. Testing totals that count only `current` documents needs the linker, so that test comes in Phase 4.
- Phase 1: `bills/blind/` was not opened. Only its folder name was seen when `bills/` was listed.

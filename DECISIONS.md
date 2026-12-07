# Decisions

## Progress

- Done: Phase 1 (setup). The libraries are installed, the expected-values table is turned into tests, and the 10 bill tests fail as planned because the parser is a stub.
- Done: Phase 2 (read the bills). `app/parser.py` reads all 10 design bills; all 10 match the expected-values table. 23 tests pass.
- Done: Phase 3 (check each bill). `app/checks.py` runs every check in the brief. All 10 design bills pass except 003 and its credit note, which go to review for the odd estimate. Every broken copy is flagged or rejected. 47 tests pass.
- Done: Phase 4a (linking). `app/linker.py` links documents and makes monthly totals. All 10 together come to £9,212.63 and 2,105 m³, and February is one row of £899.92. All nine uploads in the brief behave as described. 64 tests pass.
- Done: Phase 4b (Excel). `app/export.py` and `mappings/cloudberry.json` write the six tabs. Reopened in code, the Monthly summary adds up to £9,212.63, February is one row of £899.92, and All documents shows the three February rows together. 78 tests pass.
- Done: review fixes after Phase 4b. A code review found 7 problems. Each one got a test that failed first, then a fix. 99 tests pass, and the 10 bills still give £9,212.63 and 2,105 m³, with February at £899.92 and 219 m³.
- Done: Amendments added to `claude_code_prompt.md`. Section B is fully tested now, with two more tests (a missing amount is never a match; a partial credit plus a replacement counts only the replacement), and the linker has a guard for missing values. 106 tests pass.
- Done: Phase 5 (blind run). The first run on the 18 unseen bills is saved in `results/blind_first_run.json` (committed before any PDF was opened or code changed). Score: 177 of 179 fields correct, 0 silent errors. After five fixes, all 179 are correct and only the two bills with genuine supplier errors need review. 124 tests pass.
- Next: Phase 6 (endpoint and page).
- Not started: Phases 6 to 8.

## Output

- Phase 1: the tests compare money as `Decimal(str(value))`, so the record can hold money as Decimal or as a JSON number and the test still compares it exactly to the penny.
- Phase 1: the meter reads in the expected-values table (for example `14857E 15029V 15076V`) are checked as the opening read of the first read period followed by the closing read of each period. V means `actual` and E means `estimated`, the same as in `example_record.json`.
- Phase 2: money is held as `Decimal` in the record, with a minus sign for "CR". Turning it into JSON numbers is left to the endpoint (Phase 6).
- Phase 2: each evidence entry has `page`, `text` (the exact source line, whitespace joined into single spaces) and `value`. `value` is extra to `example_record.json`, and the Sources tab in Phase 4b needs it.
- Phase 2: the page 4 bill totals (net, VAT, gross) are kept in evidence as `page4NetAmount`, `page4VatAmount` and `page4TotalAmount`, so Phase 3 can compare them with page 1.
- Phase 2: `ledgerPosition` is `null` and `relatedDocuments` is empty until the linker (Phase 4) fills them. The `estimatedRead` note in the example comes from the checks (Phase 3).
- Phase 2: `consumption.total` comes from the "Chargeable Water Consumption" column of "Your meter information". The per-read figures are kept separately, so Phase 3 can check that they add up.
- Phase 3: `check_record(rec)` adds issues to the record and sets `reviewStatus` again. Every failed check is a `review` issue; an estimated read is a `note`. Issue types are grouped so Phase 4 can leave failed documents out of totals: `pages`, `missingValue`, `money`, `vat`, `sign`, `balance`, `period`, `reads`, `oddEstimate`, plus `unknownLayout` and `unreadableFile` from the parser.
- Phase 3: each failed sum says what we expected and what the bill shows, in pounds (for example "We expected £953.65, but the bill shows £963.65."). `expected` and `actual` are stored as text.
- Phase 3: the parser now also keeps each page's footer and "Page N of M" marker, and the page 4 billing period, in `evidence` (`footerPageN`, `pageMarkerPageN`, `page4ChargePeriod`), because the page checks need them.
- Phase 3: with the checks, 004 now matches `example_record.json` on `reviewStatus` (`ok_with_notes`) and has the estimated-read note.
- Phase 4a: `link(records)` returns `documents` (the records, with `ledgerPosition` and `relatedDocuments[].inBatch` filled in), `months`, `totals` (`total`, `usage`), `missingDocuments` (number, which documents name it, and its month if known) and `messages` (for things that make the totals possibly incomplete).
- Phase 4a: each month row has `month` (e.g. "February 2025"), `periodStart`, `usage`, `water`, `wastewater`, `sundry`, `net`, `vat`, `total`, `documents`, `state` (Final or Provisional) and `note`. `documents` lists every document in that period, including cancelled ones, so Hannah sees why February has three.
- Phase 4a: `relatedDocuments` entries now also carry `page` and `text` (the source wording). The parser writes them, with `inBatch: null`; the linker fills `inBatch`. Relations: `cancels` and `replaced_by` (credit note), `replaces` and `related_credit_note` (replacement, matching the example), and `on_statement` (a document named on a page 3 statement line).
- Phase 4b: `to_excel(result, columns=None)` takes what `link` returns and gives back the .xlsx file as bytes, ready for the endpoint in Phase 6. `columns` is a list of field keys for All documents. Leaving it out gives Essentials (15 columns); Everything is all 31.
- Phase 4b: Needs review lists every `review` or `reject` issue, plus one row for each document that is named but not uploaded, saying its month or that the totals may be incomplete. Notes, such as estimated reads, are not listed there.
- Phase 4b: Sources lists every evidence entry: labelled values, page 4 totals, the page 4 period, and each page's footer and page number. Charge and read lines have their source text in their own tabs.
- Phase 4b: the Monthly summary's Documents column lists every document in that billing period, including cancelled ones. February shows "20010472003, 20010472004, 30000158001" with the note "20010472003 cancelled out; 30000158001 cancelled out".
- Phase 4b: the file for the 10 design bills is saved at `results/design_10_bills.xlsx`.
- Review fixes: a rejected file has `layout: null`. Before, it still said `unicorn_water_v1`.
- Review fixes: a document with a page that has no text has `readMethod: null`, because not all of it was read from the text layer. Phase 8 sets `ocr` when it reads the scan.
- Phase 5: the totals now hold `awaitingReview` beside `total` and `usage`: the page 1 total of bills we'd count but whose money needs review first. Each month row has `awaitingReview` too.
- Phase 5: a month's money is `null` (a blank cell in Excel), never 0, when no bill in it is confirmed. Usage is `null` the same way. A month with both shows the confirmed amounts and the awaiting amount separately.
- Phase 5: the Monthly summary has a new column, "Awaiting review (£)", after Total (£).
- Phase 5: month notes say what's wrong in the bill's own terms, for example "20010472011 awaiting review: The total before VAT doesn't match between pages: page 1 says £1,200.53 but page 4 says £1,213.03. (and 1 more problem)". Before, they said "left out: it failed a check".
- Phase 5: results for the second run. 10 design bills: £9,212.63 confirmed and 2,105 m³. 18 blind bills: £18,195.61 confirmed, £2,843.86 awaiting review and 4,329 m³. All 28: £27,408.24 confirmed, £2,843.86 awaiting review and 6,434 m³. Saved as `results/cloudberry_all_bills.xlsx`.
- Before Phase 6: `to_json` in `export.py` writes the result as JSON with money as plain numbers (for example 1152.89). Each amount is checked to read back as exactly the same Decimal, or it is refused with an error. Read it back with `json.loads(text, parse_float=Decimal)`.
- Before Phase 6: `results/cloudberry_all_bills.json` holds the full record for all 28 documents, with links, monthly totals and missing documents. It is an example output for each one.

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
- Phase 3: each charge line is checked as rate × units rounded half-up to the penny = line net, then net + VAT = line total, then VAT = net × rate for its code (Z 0%, S 20%) within 1p. An unknown VAT code goes to review.
- Phase 3: added beyond the brief, because they are cheap and catch a water/wastewater swap: water lines add up to page 1 water, wastewater lines to page 1 wastewater, and line VAT adds up to page 1 VAT.
- Phase 3: the page check runs first. If any page is missing, out of order or from another document, the other checks are skipped. A shuffled bill otherwise gave 15 knock-on "couldn't read" messages that hid the real cause.
- Phase 3: an unknown layout gets only the page check. So a bill with page 4 removed says "Page 4 of 4 is missing", not only "doesn't look like a Unicorn Water bill".
- Phase 3: the supplier header is now looked for on every page, not only the first, so a shuffled bill is recognised as Unicorn Water and reported as out of order. This means every page is cropped.
- Phase 3: the odd-estimate limit is `ODD_USE_LIMIT = 0.5` in `checks.py`. Daily use = usage ÷ days between the read dates.
- Phase 3: broken copies are made two ways. Text changes (total, charge, reading, VAT code, label, date, CR) replace text in what pdfplumber reads from a real bill, as if the PDF said it. Page changes (remove page 4, shuffle, page from another bill) build real PDF files with pypdfium2, which pdfplumber already installs. Each text edit must find its text, or the test fails.
- Phase 4a: the parser reads document references from page 3 only. It joins the non-statement lines with spaces first, because the wording wraps. Patterns: `cancels invoice N in full`, `Replacement invoice N`, `Invoice N was cancelled by credit note N`. Statement lines with type "Credit note" or "Replacement invoice" give `on_statement`; a Payment's reference is a date, so it is skipped.
- Phase 4a: duplicates are found first. Two files are the same document if their number and these figures match: type, account, issue date, period, water, wastewater, sundry, net, VAT, total and usage.
- Phase 4a: a credit note cancels its invoice (both `cancelled_out`) when account, period and amount all match exactly. If it is smaller (same account and period), it is an `adjustment`: counted, and flagged. Anything else is `unresolved` and flagged.
- Phase 4a: totals count `current` and `adjustment` only, and leave out any document with a `pages`, `missingValue`, `money`, `vat`, `sign`, `balance`, `unknownLayout`, `unreadableFile` or `scan` issue. A month with a left-out, unresolved or missing document is Provisional, and its note says why.
- Phase 4a: gaps, overlaps and reads that don't carry over are checked between `current` bills only, grouped by account and meter and sorted by period start. The issue goes on the later bill.
- Phase 4a: `link` is safe to run again on its own output. It first removes the issues it added and resets the odd-estimate severity. Phase 6 needs this to recalculate on the server; a test checks it.
- Phase 4a: a missing document gets a month when the relationship tells us: a credit note's original or replacement, and a replacement's original or credit note, share its billing period. A document named only on a statement line has no known month, so the "totals may be incomplete" message is shown.
- Phase 4b: the mapping file holds each tab's key, name and columns (field key and header, in order), the locked columns, the presets and the Sources field names. The code knows columns only by field key. A test checks that no tab name or multi-word header from the mapping appears in quotes in the app code.
- Phase 4b: friendly words for types, statuses, positions, read types and services (for example `cancelled_out` → "Cancelled out") are in `export.py`. They describe values, not Excel layout, so they are the same for any customer.
- Phase 4b: every text cell is forced to text type, so PDF text starting with `=` or `+` stays text and never becomes a formula. Characters Excel can't store are removed instead of crashing the export. Tested by putting `=HYPERLINK(...)` in a charge description and reopening the file.
- Phase 4b: document, account, meter and SPID numbers are text (format `@`). Dates are real dates (dd/mm/yyyy). Money is a number (`#,##0.00`), and rates keep 6 decimals. Every tab has its header row frozen and filters on, and column widths fit the longest value (10 to 60 characters).
- Phase 4b: All documents is sorted by period start, then issue date, then type (invoice, credit note, replacement), so 003, its credit note and 004 sit together.
- Phase 4b: an unknown column key is refused with an error, and locked columns are always added back. This is ready for the column picker in Phase 7b.
- Review fixes: rates, units and the return-to-sewer % must be digits with at most one decimal point. A value like `2.472.200` no longer matches the row, so the row raises `unrecognisedLine` (review) and nothing is guessed. Before, it crashed the parse.
- Review fixes: money must be grouped correctly: `1,152.89` or `1152.89`. Anything else, such as `1,15,2.89`, doesn't match. A page 1 summary label whose amount doesn't match is left empty, with an `unreadableValue` issue quoting the line.
- Review fixes: any unexpected error while reading a file rejects that file only, with no values kept. Any unexpected error while checking a document adds a `checkFailed` review issue, and the linker leaves that document out of the totals. One file never stops the batch.
- Review fixes: a credit note matches its invoice only if account, both period dates and both totals are present and equal. A missing value is never a match. Before, two missing periods counted as equal.
- Review fixes: when a credit note names an invoice but doesn't match it, both are flagged (`creditNotMatched`, review). With no replacement uploaded, the invoice stays `current` and the credit note is `unresolved`. If a replacement says it replaces that invoice after that credit note, only the replacement is counted: the original and the credit note are both `unresolved`. Either way the month is Provisional.
- Review fixes: m³ per day is rounded half-up, the same as money.
- Amendments: a document is counted only if every value the totals add up is present (water, wastewater, sundry, net, VAT, total and usage). The checks already flag missing values, but records sent back to the server in Phase 6 may have lost that flag. Such a document is left out, its month is Provisional, and the linker no longer crashes.
- Phase 5: the blind run used rules only and no AI. A one-off script ran parse, check, link and export on the 18 files, with no code changes. The JSON stores Decimal amounts as text (for example "1319.61").
- Phase 5: labels on page 1 now allow no space before their value: bill number, account number, bill date, due date, billing period and every summary amount. On 20010472010 and 20010472023 the text layer gave "Bill Date / Tax Point01 September 2025". A scan of all 28 bills found no other label joined to its value, but the same cause could hit any of them.
- Phase 5: a missing value is now one of three issue types: `missingDate` (bill date, due date), `missingAmount` (any money on page 1) and `missingValue` (everything else, such as the number, account, period or usage).
- Phase 5: money is left out of the totals only for a problem with its amounts, sign, pages, layout, number or billing period: `pages`, `missingValue`, `missingAmount`, `money`, `vat`, `sign`, `balance`, `period`, `unknownLayout`, `unreadableFile`, `scan`, `checkFailed`. `period` is new: before, a billing period problem didn't leave the bill out. `balance` stays, because previous balance, payments and "Please pay" are amounts on the bill.
- Phase 5: a missing bill date or due date (`missingDate`) still needs review and makes the month Provisional, but the amounts count.
- Phase 5: usage is counted on its own rule. It is left out only for `pages`, `missingValue`, `reads`, `period`, `unknownLayout`, `unreadableFile`, `scan` or `checkFailed`. So a bill whose money is awaiting review still adds its usage when the meter reading checks pass.
- Before Phase 6: a month is Provisional if any bill counted in it needs review, for any reason, for example an odd estimate on a bill that wasn't cancelled. The bill is still counted. The note gives the first problem, for example "20010472002 needs review: The estimate may be wrong.". This replaces the Phase 5 rule that only a missing date did this.
- Before Phase 6: when only one document is uploaded, its month is Provisional with the note "Not checked against other documents."

## Edge cases

- Phase 1: the credit note's reads are expected as the same positive meter numbers as 003, while its usage (-281) and money are negative.
- Phase 1: the period ends the day before the last read date (for example 28 Feb against a read on 01 Mar). The tests expect the period dates, not the read dates.
- Phase 2: the credit note has no "Please pay" line (it says "Credit total"), so its `amountToPay` is `null`. It also has no due date, so `dueDate` is `null`.
- Phase 2: page 4 of the credit note prints its lines without "CR", so the parser makes the charge money, the quantity and the per-read usage negative. Meter readings stay positive.
- Phase 2: the column heading "Number Size (mm) (m3) (%)" contains a digit ("m3"). The known headings are listed by name so they are not flagged.
- Phase 2: blank lines are skipped on page 4. One blank line after a wrapped charge name had added a trailing space to the description; a test caught it.
- Phase 2: an unknown layout keeps each label match in `evidence` with `suggested: true`. All record fields are left empty, including reads and charges.
- Phase 2: a page with no text raises a `scan` issue (review). The OCR itself is Phase 8.
- Phase 3: 003 and the credit note go to review. Their estimated period gives 18.2 m³ a day against 7.8 m³ in the actual period (more than 50% above). The other eight bills are within 1% between periods. Phase 4 turns this into a note once both are `cancelled_out`.
- Phase 3: "Credits and rebilled charges" only appears on 005. When it is absent it counts as £0.00 in the balance check; the record still holds `null`.
- Phase 3: "Please pay" is checked only on invoices and replacement invoices. The credit note has no "Please pay".
- Phase 3: a credit note's reads are checked with the sign flipped: closing − opening = −usage.
- Phase 3: days charged is compared with the days in the period, counting both ends (1 to 28 February = 28 days).
- Phase 3: a valid bill with an unpaid balance (002 with £953.65 carried forward and "Please pay" £1,960.34) passes. The same bill with the balance not carried forward fails the balance check.
- Phase 3: a real bug fixed. Clearing the fields of an unknown layout had set `layout` back to `unicorn_water_v1`. A test now checks it stays `null`.
- Phase 4a: 003 + 005. 005's statement names the credit note and 004, which are listed as missing with month unknown. The reads don't carry over: 003 ended at its estimate 15138, and 005 starts at 15076. Both bills are still counted, because the brief only leaves out documents that failed a money, sign, page, layout or missing-value check.
- Phase 4a: credit note + 004. The credit note is `unresolved` because 003 isn't uploaded, even though 004 is, as the brief says. February is £899.92 and Provisional, with 003 missing.
- Phase 4a: 003 + credit note. Both cancel out, so February is £0.00 and Provisional, with 004 missing (its month comes from the credit note).
- Phase 4a: only 003 is counted at £1,152.89, Final, even though it needs review for the odd estimate. Without the credit note there is nothing to show it was replaced. Its review flag stays.
- Phase 4a: a file with no billing period (rejected or unknown layout) can't go in a month, so it adds a "totals may be incomplete" message.
- Phase 4a: 001 + 002 + 006 flags a gap (31/01/2025 to 01/04/2025) and reads that don't carry over (14857 against 15332) on 006. February and March get no rows, because no document covers them.
- Phase 4b: "Needs review" is both a tab name (from the mapping) and the friendly word for the `needs_review` status (in the code). The names test allows status words.
- Phase 4b: m³ per day uses the days between the two read dates, so it is blank if they are the same day or reversed. For a credit note it is negative, like its usage.
- Phase 4b: a rejected file has no document number or period, so it sorts to the end of All documents with blank locked columns. Its file name is shown in Needs review (and in the File name column under Everything).
- Review fixes: before the fix, 003 + 004 + a credit note that didn't match counted 003 and 004 together (£2,052.81 for February). Now February counts only 004 (£899.92), marked Provisional.
- Review fixes: a partial credit (`adjustment`) with no replacement still works as before. It is counted and flagged, and the invoice stays `current`. If a replacement is uploaded too, the partial credit and the original both become `unresolved`.
- Amendments: a credit smaller than its invoice, with the same account and period, stays an `adjustment` when it is uploaded alone with the invoice. If a replacement says it replaces that invoice, only the replacement is counted: the invoice and the credit are both `unresolved` and flagged, and the month is Provisional. A test covers both cases.
- Phase 5: 20010472011 (page 1 net and total £1,200.53, page 4 £1,213.03) and 20010472022 (2.0925 × 228 = £477.09, but the bill shows £485.49) are genuine supplier errors. Their figures are kept as printed and both stay flagged.
- Phase 5: a bill missing only its usage now still counts its money. One older test expected that bill's money to be left out; it now expects £1,960.34 and 232 m³, following the new rule.
- Phase 5: "Awaiting review" uses the page 1 total of `current` and `adjustment` bills, the same ones that would be counted once reviewed.

## Trade-offs

- Phase 1: the totals line (£9,212.63 and 2,105 m³) is only checked against the table for now, as a check that the table is consistent. Testing totals that count only `current` documents needs the linker, so that test comes in Phase 4.
- Phase 1: `bills/blind/` was not opened. Only its folder name was seen when `bills/` was listed.
- Phase 2: `customerName` is the line under `UNICORN WATER` on page 1. It is read by position, not by a label, because the bill has no label for it.
- Phase 2: any line in the charges table that has no digit and isn't a heading is joined onto the charge before it. That covers the wrapped "Volumetric"/"Metering". A new heading with no numbers would also be joined onto the previous charge's name. It would show up as an odd name, and no money would be lost.
- Phase 2: the password test fakes pdfplumber's password error instead of using a real locked PDF, because none of the installed libraries can write one. The broken-file and blank-page tests use real files (a hand-written minimal PDF).
- Phase 2: no checks are made on page order, page count or missing values yet. Those are Phase 3.
- Phase 3: text changes are made to the extracted text, not by editing the PDF bytes. Editing text inside a PDF needs a PDF-writing library the project doesn't have. The checks see exactly what they would see from such a PDF.
- Phase 3: when the pages are wrong, Hannah sees only the page problem. Once she uploads a corrected file, she'll see any other problems.
- Phase 3: the page count comes from "Page N of M" on the bill, not a fixed 4, so a longer bill from this supplier is not wrongly flagged.
- Phase 4a: a month with nothing counted still gets a row (£0.00, Provisional) if any document covers it, so a cancelled-out February doesn't just disappear.
- Phase 4a: a credit note that names an invoice already cancelled by another credit note isn't handled specially. It is matched like the first one. The brief doesn't cover it, and none of the 10 bills do it.
- Phase 4a: gap and read-carry-over issues are `review`, but they don't leave the bill out of the totals. That keeps to the brief's list of checks that do.
- Phase 4b: no total row on the Monthly summary. It would be counted twice by anyone who adds up the column, and it would be sorted in with the months by the filters. The totals are in `link`'s `totals` for the page in Phase 6.
- Phase 4b: `results/*.xlsx` is added to `.gitignore`, because the Excel files hold customer bill data, the same as `bills/`.
- Review fixes: an unexpected reading error rejects the whole file rather than keeping the values read before the error, because a half-read record could look complete.
- Review fixes: the linker and the export are not protected the same way. They work on the whole upload, not one file, so an error there is a bug to fix, not a bad file.
- Phase 5: the first score was checked by comparing the main fields with the PDFs using a separate PDF reader. The second score was not checked against the PDFs again. It comes from comparing the second run with the saved first run field by field. Only the two issue dates changed, and both match the dates in the file names.
- Future work, not built: Phase 9 (scans). A page with no text is flagged as a scan and goes to review, but it isn't read with OCR. Reading it would need Tesseract in the container, and every scan would still need a person to check it.

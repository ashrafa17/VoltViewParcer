# Decisions

## Output

- **Money is `Decimal`, written to JSON as plain numbers.** Each amount must read back exactly, or it is refused, so totals are exact to the penny.
- **Totals have three figures: `total` (confirmed), `awaitingReview` and `usage`.** Awaiting review is the page 1 total of bills that would count but whose money needs checking first. Unconfirmed money is visible without being added in.
- **A month's money is blank, never 0, when nothing in it is confirmed.** A 0 would look like a real figure.
- **A month is Provisional** if a counted bill needs review, if a document is left out, unresolved or missing, or if only one document was uploaded ("Not checked against other documents."). Otherwise it is Final.
- **Month notes name the problem in the bill's own terms**, for example "page 1 says £1,200.53 but page 4 says £1,213.03". The user can check it against the PDF.
- **Every value keeps the page and exact line it came from** (`evidence`, and the Sources tab), so each figure can be traced to the bill.
- **No total row on the Monthly summary.** Anyone adding up the column would count it twice.
- **Spreadsheet text cells are forced to text**, so PDF text starting with `=` can't become a formula. Document, account and meter numbers stay text, so long numbers survive.

## Approach

- **A bill is Unicorn Water only if** page 1 starts with `UNICORN WATER`, every page has the `Account N | Bill/Credit note N` footer, and a page has "Your meter information". Anything else is an unknown layout: its values are suggestions only and it goes to review. Another supplier's bill is never read with the wrong rules.
- **Document type comes from the page 1 header.** A replacement needs page 3's exact adjustment sentence. There's no keyword search, which could match the wrong line.
- **Nothing is guessed.**
  - A label matching twice with different values is left empty and flagged.
  - So is an unreadable value, and money not grouped as `1,152.89` or `1152.89`.
- **Page 1 labels may have no space before their value.** Two unseen bills (20010472010, 20010472023) printed "Bill Date / Tax Point01 September 2025".
- **Every charge line is checked:**
  - rate × units (rounded half-up) = net;
  - net + VAT = total;
  - VAT matches its code.

  Charge lines must also add up to page 1's water, wastewater and VAT, which catches a water/wastewater swap.
- **The page check runs first.** If it fails, the other checks are skipped, so knock-on messages don't hide the real cause.
- **Money leaves the confirmed total only for a problem with** its amounts, sign, pages, layout, number, period or balance, or a check that failed to run. A missing issue or due date needs review, but the money counts.
- **Usage counts when the meter reading checks pass**, even if the money is awaiting review.
- **Duplicates:**
  - Same number and same main figures: counted once.
  - Same number, different figures: neither counts until the user checks.
- **Credit notes:**
  - A credit note cancels its invoice only if account, both period dates and both totals are present and equal. A missing value never matches.
  - A smaller credit with the same account and period is an `adjustment`, which is counted and flagged.
  - Anything else is unresolved.
  - If a replacement names the invoice, only the replacement counts.
- **A document named on another bill but not uploaded is listed as missing**, with its month if the relationship gives one. If it doesn't, the user is told the totals may be incomplete.
- **Gaps, overlaps and reads that don't carry over** are checked only between current bills with the same supplier, account and meter.
- **The server recalculates links, approvals and totals on every review and export.** Records sent back are type-checked, and any it can't handle get a plain 400.
- **Nothing is stored or logged.** Uploads stay in memory, and the access log is off.
- **A flagged bill can be accepted** only if it meets all of these:
  - it is a current invoice or replacement;
  - it has its number, its period and all page 1 amounts;
  - water + wastewater + sundry = net, and net + VAT = total;
  - its only money problems are with charges, VAT or balance.

  It then counts at its page 1 total, the amount the supplier asks for. No figure is changed, and the spreadsheet says "Accepted by user".
- **AI fallback:**
  - It runs only when the user asks, and only for a text PDF the parser doesn't recognise.
  - A value is kept only if the AI's exact quote is on the page it names and contains it.
  - An AI-read bill counts in no total until approved.
  - It is checked for duplicates only against other AI bills, so it can't knock out a bill read by the rules.

## Edge cases

- **20010472003, credit note 30000158001 and replacement 20010472004:** the credit cancels 003 exactly, so February 2025 counts only 004, giving £899.92 and 219 m³.
- **Credit note + 004 without 003:** the credit note is unresolved. February is £899.92, Provisional, with 003 missing.
- **003 + credit note only:** they cancel out. February is £0.00 and Provisional, with 004 missing. The month keeps its row so it doesn't disappear.
- **003 + 004 + a credit note that doesn't match:** only 004 counts (£899.92, Provisional), not £2,052.81.
- **003's estimate averages 18.2 m³ a day, against 7.8 m³ actual.** That is over the 50% limit, so it goes to review. Once 003 is cancelled out, it becomes a note.
- **20010472011 (page 1 £1,200.53, page 4 £1,213.03) and 20010472022 (2.0925 × 228 = £477.09, but the bill shows £485.49)** are genuine supplier errors. They are kept as printed and stay flagged, which gives £2,843.86 awaiting review across the 28 bills.
- **002 carries forward an unpaid £953.65 and asks for £1,960.34.** It passes the balance check.
- **The credit note has no due date or "Please pay" line,** so both are empty, and its page 4 lines have no "CR", so the parser makes them negative.
- **A page with no text** is flagged as a scan and goes to review.

## Trade-offs

- **The AI fallback is built but switched off for this submission.** It has been tested with simulated AI replies only, never with the real service, so how well the real model reads an unfamiliar bill is unknown. It switches on when `ANTHROPIC_API_KEY` and `AI_ACCESS_CODE` (at least 12 characters) are set. Until then, the page says only "We don't store your files."
- **No limit on wrong access-code guesses**, because a lockout needs stored state. The 12-character minimum makes guessing impractical.
- **The AI reads only net, VAT and total.** In a month with an approved AI bill, the water, wastewater and sundry columns add up only the bills that have them.
- **Scans are not read with OCR.** It would need Tesseract, and every scan would still need checking by hand.
- **The server doesn't re-run the bill checks on records sent back.** It checks types and approval rules, and ignores a forged approval, but trusts the issues: they are the user's own records.
- **An unexpected reading error rejects the whole file,** rather than keeping half a record that could look complete.
- **Gaps and reads that don't carry over go to review**, but don't take money out of the totals: they are about the meter, not the amounts.
- **The second blind-run score wasn't re-checked against the PDFs.** It comes from comparing the second run with the saved first run, field by field. Only the two issue dates changed, and both match the file names.
- **No database, logins, saved column choices or learned templates.** Each would mean storing the customer's data.

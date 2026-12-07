# Blind run scores

Checked against the 18 PDFs in `bills/blind/`. First run: checked by comparing the main fields with the PDFs using a separate PDF reader. The second run was compared field by field with the saved first run (`blind_first_run.json`). The only changes are the two issue dates, which now read 01/09/2025 and 01/09/2026.

| | First run (rules only, no AI) | Second run (after fixes) |
|---|---|---|
| Documents | 18 | 18 |
| Main fields checked | 179 | 179 |
| Correct | 177 (98.9%) | 179 (100%) |
| Missing and flagged | 2 | 0 |
| Silent errors | 0 | 0 |
| Documents flagged for review | 4 (22%) | 2 (11%) |
| Genuine supplier errors flagged | 2 (20010472011, 20010472022) | 2 (20010472011, 20010472022) |
| Parser misses | 2 (issue date on 20010472010 and 20010472023) | 0 |
| Confirmed total | | £18,195.61 |
| Awaiting review | | £2,843.86 |
| Usage | | 4,329 m³ |

The second run's 179 correct assumes the 177 values found correct in the first run's PDF comparison are still right. They didn't change between runs.

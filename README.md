# Water bill reader

Reads Unicorn Water bills (PDFs with a text layer) and turns them into monthly totals and a spreadsheet.

- Pulls the figures, meter readings, charges and dates from each bill, and quotes the words on the page that each value came from.
- Checks each bill: do the charges add up, do the meter readings follow on from each other, are any pages missing?
- Links credit notes and replacement bills to the bills they cancel. It counts duplicates once, and lists documents that are named on a bill but weren't uploaded.
- Works out totals by month. Any bill that fails a check stays out of the confirmed total until a person accepts it.
- Exports everything to Excel.

Nothing is stored: files are read in memory, and the app writes no access log.

**Live:** https://voltview-parser.vercel.app

## Run it locally

Needs Python 3.12.

```sh
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt   # on macOS/Linux: .venv/bin/python
.venv/Scripts/python -m uvicorn app.main:app --port 8000
```

Then open http://localhost:8000. You can also build the `Dockerfile`, which serves the app on `$PORT` (80 if `PORT` isn't set).

## Run the tests

```sh
.venv/Scripts/python -m pytest -q
```

Most tests read the 10 sample bills in `bills/design/`. Those PDFs hold customer data, so they are not in this repository, and without them those tests fail. The tests never call a real AI service.

## API

All responses are JSON, except `/api/export`. Uploads are limited to 4 MB per request. Money is sent as plain numbers in pounds, and usage in m³.

### `POST /api/parse`

Send one or more PDFs as `multipart/form-data`, each in a field called `files`.

```sh
curl -F "files=@bill.pdf;type=application/pdf" https://voltview-parser.vercel.app/api/parse
```

In Windows PowerShell, type `curl.exe` instead of `curl`.

The response has:

- `documents`: one record per file;
- `months`: the totals for each month;
- `totals`: the totals for the whole upload;
- `missingDocuments`;
- `messages`;
- `preview` (used by the page);
- `ai`: whether AI reading is switched on.

The example below is a real response for one sample bill, shortened at the `…` marks:

```json
{
  "documents": [
    {
      "schemaVersion": "1.0",
      "sourceFile": "2025-01-01_20010472001.pdf",
      "readMethod": "text_layer",
      "layout": "unicorn_water_v1",
      "documentType": "invoice",
      "reviewStatus": "ok_with_notes",
      "ledgerPosition": "current",
      "supplierName": "Unicorn Water",
      "invoiceNumber": "20010472001",
      "invoiceDate": "2025-01-01",
      "chargeStartDate": "2024-12-01",
      "chargeEndDate": "2024-12-31",
      "waterAmount": 573.55,
      "wastewaterAmount": 380.1,
      "sundryAmount": 0.0,
      "netAmount": 953.65,
      "vatAmount": 0.0,
      "totalAmount": 953.65,
      "consumption": { "total": 232, "unit": "m3", "hasEstimate": true },
      "meterReadings": [
        {
          "meterSerialNumber": "980764231",
          "startDate": "2024-12-01", "startReading": 14380, "startType": "estimated",
          "endDate": "2024-12-21", "endReading": 14530, "endType": "actual",
          "consumption": 150,
          "page": 4,
          "text": "980764231 14380 E 01/12/2024 14530 V 21/12/2024 150"
        },
        "…"
      ],
      "charges": ["…"],
      "issues": [
        {
          "type": "estimatedRead",
          "severity": "note",
          "description": "This bill uses estimated meter readings (14380 on 01/12/2024 and 14612 on 01/01/2025).",
          "expected": null,
          "actual": null
        },
        "…"
      ],
      "approval": { "allowed": false, "approved": false },
      "…": "…"
    }
  ],
  "months": [
    {
      "month": "December 2024", "periodStart": "2024-12-01", "usage": 232,
      "water": 573.55, "wastewater": 380.1, "sundry": 0.0, "net": 953.65, "vat": 0.0, "total": 953.65,
      "awaitingReview": null, "documents": ["20010472001"],
      "state": "Provisional", "note": "Not checked against other documents."
    }
  ],
  "totals": { "total": 953.65, "awaitingReview": 0.0, "usage": 232 },
  "missingDocuments": [],
  "messages": [],
  "preview": { "…": "…" },
  "ai": false
}
```

When a bill's money fails a check, the bill is left out of `totals.total`, and its page 1 total goes into `totals.awaitingReview` instead. Some of these bills can be accepted: those whose page 1 figures add up, and whose only problem is with the charges, VAT or balance. Their `approval.allowed` is `true`.

### `POST /api/review`

Send back the `documents` from `/api/parse`, plus the invoice numbers the user accepts. Only bills with `approval.allowed: true` can be accepted. The server works out the links, approvals and totals again, and returns the same shape as `/api/parse`.

```sh
curl -H "Content-Type: application/json" \
  -d '{"records": [ …documents from /api/parse… ], "approved": ["20010472011"]}' \
  https://voltview-parser.vercel.app/api/review
```

If a record can't be read, or a bill can't be accepted, the response is a 400 with a plain message in `detail`.

### `POST /api/export`

Takes the same body as `/api/review`, plus an optional `columns` list. That list picks the All documents columns, and `GET /api/columns` lists the ones you can choose. The response is the Excel file `water-bills.xlsx`.

```sh
curl -H "Content-Type: application/json" -d @records.json -o water-bills.xlsx \
  https://voltview-parser.vercel.app/api/export
```

### AI reading

`POST /api/ai-read` reads a bill whose layout the app doesn't recognise with Claude. It only works when the `ANTHROPIC_API_KEY` and `AI_ACCESS_CODE` environment variables are both set, and the code is at least 12 characters. It is switched off on the live site, where it answers 404. See `DECISIONS.md`.

## More

- `DECISIONS.md`: the choices made and the trade-offs.
- `results/`: example output for the 28 sample bills.

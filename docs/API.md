# CA AI backend API (v0.1)

For the frontend. The backend runs on the CA's PC and listens on **`http://127.0.0.1:8765` only**.
Start it with `python -m ca_ai serve`. Interactive docs with every field: `http://127.0.0.1:8765/docs`.
CORS allows `http://localhost:<any port>`, `http://127.0.0.1:<any port>` and Tauri windows.

## The flow the UI follows
1. **Client setup.** `POST /companies` → then `PUT /companies/{id}/ledgers` (JSON), `POST .../ledgers/upload` (CSV/XLSX),
   or `POST .../ledgers/sync` (read from Tally).
2. **Upload a bank statement.** `POST /companies/{id}/batches` (multipart: `file`, `bank_ledger`). The answer comes back at
   once with `status: "mapping"`. Poll `GET /batches/{id}` every 2–3 s until `status` is `"proposed"`
   (the model takes several seconds per line on a CPU).
3. **Review sheet.** Show `lines`. Highlight `needs_review: true` (the model chose) and `ledger: null` (the model asked the CA).
   The CA picks or confirms a ledger: `PATCH /batches/{id}/lines/{line_no}`. **Every decision teaches the system**:
   the same pattern is mapped by rule next time (`source: "rule"`).
4. **Checks.** `checks` in the batch view (or `GET /batches/{id}/checks`): `error` blocks everything, `review` blocks approval,
   `warning` is information only.
5. **Test in the shadow company.** `POST /batches/{id}/post-shadow` posts to the copy of the books and returns Tally's result
   (`shadow_result`). Status becomes `shadow_posted` only if Tally accepted every voucher.
6. **Approve.** `POST /batches/{id}/approve` with the CA's name.
7. **Post to the live books.** `POST /batches/{id}/post-live` with `confirm: true`. Show a second confirmation dialog first.

Batch status: `mapping → proposed → shadow_posted → approved → posted` (or `post_failed`, which is locked: check Tally
before doing anything else). Changing a line after the shadow post moves the batch back to `proposed`.

## Endpoints
| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/health` | | status, model, `ollama_running`, `tally_running`, `audit_log` |
| GET | `/companies` | | list of companies |
| POST | `/companies` | `{name, tally_company?, shadow_company?}` | company (shadow defaults to `"<name> (Shadow)"`) |
| GET | `/companies/{id}` | | company |
| GET | `/companies/{id}/ledgers` | | `[{name, group, is_cash_or_bank}]` |
| PUT | `/companies/{id}/ledgers` | `{ledgers: [{name, group}]}` | `{company_id, count}` (replaces the list) |
| POST | `/companies/{id}/ledgers/upload` | multipart `file` (.csv/.xlsx: `ledger,group`) | `{company_id, count}` |
| POST | `/companies/{id}/ledgers/sync` | | `{company_id, count}` (from Tally) |
| GET | `/companies/{id}/batches` | | `[{id, status, source_file, bank_ledger, created_at}]` |
| POST | `/companies/{id}/batches` | multipart `file`, `bank_ledger` | batch view (status `mapping`) |
| GET | `/batches/{id}` | | batch view |
| POST | `/batches/{id}/map` | | re-run mapping for lines still unmapped (e.g. after Ollama was down) |
| PATCH | `/batches/{id}/lines/{line_no}` | `{ledger, reviewer, note?}` | `{line, rule}` |
| GET | `/batches/{id}/checks` | | `[check]` |
| GET | `/batches/{id}/tally.xml?target=shadow\|live` | | the exact Tally XML (preview / download) |
| POST | `/batches/{id}/post-shadow` | | batch view |
| POST | `/batches/{id}/approve` | `{reviewer}` | batch view |
| POST | `/batches/{id}/post-live` | `{reviewer, confirm: true}` | batch view |
| GET | `/companies/{id}/rules` | | what the system has learned: `[{key, drcr, ledger, confirmations, status}]` |
| POST | `/companies/{id}/rules/forget` | `{key, drcr, reviewer}` | `{removed: true}` |
| GET | `/companies/{id}/teach/export?bank_ledger=...` | | JSONL fine-tuning data from the CA's decisions |
| GET | `/teach/tool-examples` | | the worked examples that teach the agent its tools |
| POST | `/companies/{id}/ask` | `{question}` | `{answer, steps: [{tool, args, result}], proposals, finished}` |
| GET | `/audit?limit=&offset=` | | audit entries |
| GET | `/audit/verify` | | `{ok, problems}` (hash chain intact?) |

## Batch view (shape)
```json
{
  "id": 1, "company_id": 1, "status": "proposed", "bank_ledger": "HDFC Bank", "source_file": "oct.csv",
  "created_at": "2026-11-05T12:00:00+00:00", "approved_by": null, "approved_at": null,
  "shadow_result": null, "live_result": null,
  "summary": {"lines": 4, "pending": 0, "by_rule": 1, "by_model": 3, "without_ledger": 1, "reviewed": 0,
              "errors": 1, "to_review": 3, "warnings": 0},
  "lines": [{
    "line_no": 1, "date": "2026-10-01", "narration": "UPI-STATE POWER-ELEC BILL", "reference": "",
    "drcr": "Dr", "debit": "4320.00", "credit": "0.00", "amount": "4320.00", "balance": "195680.00",
    "ledger": "Electricity Charges", "proposed_ledger": "Electricity Charges", "source": "model",
    "needs_review": true, "reason": "electricity bill paid by UPI", "reviewed_by": null, "reviewed_at": null,
    "voucher_type": "Payment"
  }],
  "checks": [{"code": "unmapped", "severity": "error", "message": "no ledger: the model asked for a CA decision", "line_no": 4}]
}
```
- Money is always a **string** with two decimals (exact; never parse it as a float). Format it in the UI with Indian grouping.
- `source`: `rule` (learned from the CA, no review needed), `model` (always review), `none` (the model was unavailable),
  `pending` (not mapped yet).
- `shadow_result` / `live_result`: `{created, altered, errors, line_errors, ok, company, vouchers, at}` plus `verified` for the shadow post.

## Errors
Every error is `{"detail": "...", "problems": ["..."]}`. `problems` lists what to fix, e.g. `"line 4: no ledger: ..."`.
- `400`: bad input (unreadable file, unknown ledger, missing `confirm`)
- `404`: not found
- `409`: not allowed in the batch's current state (e.g. approving before the shadow post)
- `503`: Ollama or TallyPrime isn't reachable on this PC

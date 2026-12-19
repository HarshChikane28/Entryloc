# CA AI backend API (v0.1)

For the frontend. The backend runs on the CA's PC and listens on **`http://127.0.0.1:8765` only**.
Start it with `python -m ca_ai serve`. Interactive docs with every field: `http://127.0.0.1:8765/docs`.
CORS allows `http://localhost:<any port>`, `http://127.0.0.1:<any port>` and Tauri windows.

## Signing in (2026-12-17)
Every endpoint needs a signed-in user, except `GET /health`, `GET /auth/status`, `POST /auth/setup` and
`POST /auth/login` (and the docs). Send the session as `Authorization: Bearer <token>`; without it the answer is
**401**. Users live in Entryloc's own database on this PC.

| Endpoint | What it does |
|---|---|
| `GET /auth/status` | `{has_users, user}`: whether anyone can sign in yet, and who the token belongs to |
| `POST /auth/setup` | `{username, display_name, password}`: the first user (only while there are none); returns `{token, user}` |
| `POST /auth/login` | `{username, password}` → `{token, user}`. 401 wrong; 429 after 5 wrong tries (wait a minute) |
| `POST /auth/logout` | ends this session |
| `GET /users`, `POST /users` | who can sign in; add a user (`{username, display_name, password}`) |
| `POST /users/me/password` | `{old_password, new_password}`; signs the user out everywhere |
| `GET /companies?software=tally\|quickbooks` | clients of one software (no filter: all) |
| `POST /companies` | add `software: "quickbooks"` and `quickbooks_realm` for a QuickBooks client |
| `GET /quickbooks/connections` | QuickBooks companies connected on this PC (local token file; no token values) |

- A session ends after 30 minutes without use, 12 hours in all, or on sign-out. The app also signs out after
  15 minutes without a key press or click.
- `reviewer` in any request is replaced by the signed-in user's name: nobody can act under someone else's name.
- Posting and reading ledgers from Tally answer 409 for a QuickBooks client (not built for QuickBooks yet).
- Forgotten password: `python -m ca_ai user reset-password <name>` on this PC.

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
4b. **New ledgers.** A line can need a ledger that isn't in the list yet. The model may propose one (`new_ledger.status:
   "proposed"` on the line; the name must appear in the line's narration, the group must be one of Tally's), or the CA
   creates one while reviewing: `POST /batches/{id}/lines/{line_no}/new-ledger`. A proposal blocks posting until the CA
   approves it (`POST /new-ledgers/{id}/approve`, optionally correcting name, group or details) or rejects it
   (`POST /new-ledgers/{id}/reject`, which clears the lines booked to it). Approved ledgers are created in Tally
   **before** the vouchers: in the shadow company at step 5, in the live company at step 7, and then they join the
   client's ledger list. A ledger already in Tally under another group is never overwritten: the post stops and says so.
4c. **Voucher numbers.** Each client has `voucher_numbering` (`GET /voucher-numbering` lists the choices). `next_free`
   (built, the default): at step 5 the backend reads each voucher type's numbering in Tally; for Manual types each
   voucher gets the next number after the highest plain number used in the real books and the copy, shown as
   `voucher_number` on the line before approval and kept for step 7. Automatic types are numbered by Tally
   (`voucher_number: null`). `batch_pattern` (built 2026-11-17): each voucher of a Manual type gets `EL/<batch>/<line>`, e.g. `EL/12/3`; step 5 stops with `409` if one of them is already used in either company. Step 5 stops with
   `409` if the copy numbers vouchers differently from the real books (method or "prevent duplicates"); step 7 stops
   with `409` if one of the numbers was used in the real books meanwhile. Nothing is written in either case.
5. **Test in the shadow company.** `POST /batches/{id}/post-shadow` posts to the copy of the books and returns Tally's result
   (`shadow_result`). Status becomes `shadow_posted` only if Tally accepted every voucher.
6. **Approve.** `POST /batches/{id}/approve` with the CA's name.
7. **Post to the live books.** `POST /batches/{id}/post-live` with `confirm: true`. Show a second confirmation dialog first.

Batch status: `mapping → proposed → shadow_posted → approved → posted` (or `post_failed`, which is locked: check Tally
before doing anything else). Changing a line after the shadow post moves the batch back to `proposed`.

## Endpoints
| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/health` | | status, model, `model_provider`, `model_running` (also as `ollama_running`), `tally_running`, `audit_log` |
| GET | `/model` | | the model in use: `{provider, url, model, source ("app"/"environment"), running, models[], providers[]}` |
| GET | `/model/server-models?provider=&url=` | | models a server on this PC offers: `{running, models[], error?}` |
| POST | `/model/check` | `{provider?, url?, model?}` (empty: the model in use) | compatibility check: `{ok, checks:[{name, ok, seconds, detail}]}`; saves nothing |
| PUT | `/model` | `{provider, url?, model, reviewer}` | switch the engine's model (saved on this PC, logged); 400 if the address isn't on this PC |
| POST | `/model/reset` | `{reviewer}` | back to the environment settings (Ministral by default) |
| GET | `/companies` | | list of companies |
| POST | `/companies` | `{name, tally_company?, shadow_company?}` | company (shadow defaults to `"<name> (Shadow)"`) |
| GET | `/companies/{id}` | | company |
| GET | `/voucher-numbering` | | `[{choice, label, available}]` |
| PUT | `/companies/{id}/voucher-numbering` | `{voucher_numbering, reviewer}` | company |
| GET | `/companies/{id}/ledgers` | | `[{name, group, is_cash_or_bank}]` |
| PUT | `/companies/{id}/ledgers` | `{ledgers: [{name, group}]}` | `{company_id, count}` (replaces the list) |
| POST | `/companies/{id}/ledgers/upload` | multipart `file` (.csv/.xlsx: `ledger,group`) | `{company_id, count}` |
| POST | `/companies/{id}/ledgers/sync` | | `{company_id, count}` (from Tally) |
| GET | `/companies/{id}/batches` | | `[{id, status, source_file, bank_ledger, created_at}]` |
| POST | `/companies/{id}/batches` | multipart `file`, `bank_ledger` | batch view (status `mapping`) |
| GET | `/batches/{id}` | | batch view |
| POST | `/batches/{id}/map` | | re-run mapping for lines still unmapped (e.g. after Ollama was down) |
| PATCH | `/batches/{id}/lines/{line_no}` | `{ledger, reviewer, note?}` | `{line, rule, also_mapped}` (`also_mapped`: other unreviewed lines with the same pattern, mapped at once by this decision) |
| POST | `/batches/{id}/lines/{line_no}/new-ledger` | `{name, group, details?, reviewer, note?}` | `{line, rule, new_ledger}` (approved at once) |
| GET | `/companies/{id}/new-ledgers?status=` | | `[new ledger]` (`proposed`, `approved`, `created`, `rejected`) |
| POST | `/companies/{id}/new-ledgers` | `{name, group, details?, proposed_by, reason?}` | new ledger (`proposed`) |
| GET | `/new-ledgers/{id}` | | new ledger |
| POST | `/new-ledgers/{id}/approve` | `{reviewer, name?, group?, details?}` | new ledger (`approved`) |
| POST | `/new-ledgers/{id}/reject` | `{reviewer, reason?}` | new ledger (`rejected`) |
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
| POST | `/companies/{id}/chat` | `{question, history?: [{role, content}]}` | Ask Entryloc (read-only): `{answer, finished, seconds, unverified_figures[], sources: [{statement_id, file}], steps[], model}`. Figures in the answer that no tool returned are listed in `unverified_figures` |
| POST | `/companies/{id}/chat/warm-up` | | 202; the model reads the chat's fixed prompt in the background, so the first question is faster (the app calls it when the chat opens) |
| GET | `/audit?limit=&offset=` | | audit entries |
| GET | `/audit/verify` | | `{ok, problems}` (hash chain intact?) |

## Jobs: the model works a Tally import sheet (no one in between)
1. `POST /companies/{id}/jobs` (multipart `file`, a Tally import `.xlsx`). The answer comes at once with
   `status: "running"`; poll `GET /jobs/{id}`. The local model reads the sheet and calls typed Tally tools; every
   entry goes to the **copy** company only, behind the guards (dates and names must be in the sheet, Tally's groups
   only, nothing overwritten, no repeated voucher numbers, educational-mode dates left out). Every tool call is in
   the audit log. Status becomes `copy_posted` (or `failed`).
2. The CA reviews `items` (what reached the copy), `held_for_ca` and `left_out`, and checks the copy in Tally.
3. `POST /jobs/{id}/approve` `{reviewer}`, then `POST /jobs/{id}/post-live` `{reviewer, confirm: true}`: the same
   entries go to the real books, checked against the real books first. An item is `held` (never sent) if its
   ledger is there under another group or opening balance, if a voucher's number is taken there, or if a voucher
   uses a ledger that is missing or grouped differently there than in the copy. Status: `posted`, or
   `post_failed` (locked) if Tally refused something.

| Method | Path | Body | Returns |
|---|---|---|---|
| POST | `/companies/{id}/jobs` | multipart `file` | job view (`running`) |
| GET | `/companies/{id}/jobs` | | `[{id, status, source_file, created_at}]` |
| GET | `/jobs/{id}` | | job view: `summary`, `items`, `held_for_ca`, `left_out`, `model_answer`, `live_result` |
| POST | `/jobs/{id}/approve` | `{reviewer}` | job view |
| POST | `/jobs/{id}/post-live` | `{reviewer, confirm: true}` | job view |

From the command line: `.\scripts
un-job.ps1 -File <sheet.xlsx>` (starts the Codespace model, runs the job,
stops the Codespace), then `python -m ca_ai job approve <id> --by "<CA>"` and `job post-live <id> --by "<CA>" --confirm`.

## Batch view (shape)
```json
{
  "id": 1, "company_id": 1, "status": "proposed", "bank_ledger": "HDFC Bank", "source_file": "oct.csv",
  "created_at": "2026-11-05T12:00:00+00:00", "approved_by": null, "approved_at": null,
  "shadow_result": null, "live_result": null,
  "summary": {"lines": 4, "pending": 0, "by_rule": 1, "by_name": 0, "by_model": 3, "without_ledger": 1, "reviewed": 0,
              "errors": 1, "to_review": 3, "warnings": 0},
  "lines": [{
    "line_no": 1, "date": "2026-10-01", "narration": "UPI-STATE POWER-ELEC BILL", "reference": "",
    "drcr": "Dr", "debit": "4320.00", "credit": "0.00", "amount": "4320.00", "balance": "195680.00",
    "ledger": "Electricity Charges", "proposed_ledger": "Electricity Charges", "source": "model",
    "needs_review": true, "reason": "electricity bill paid by UPI", "reviewed_by": null, "reviewed_at": null,
    "voucher_type": "Payment", "voucher_number": "106", "new_ledger": null
  }],
  "checks": [{"code": "unmapped", "severity": "error", "message": "no ledger: the model asked for a CA decision", "line_no": 4}]
}
```
- Money is always a **string** with two decimals (exact; never parse it as a float). Format it in the UI with Indian grouping.
- `source`: `rule` (learned from the CA, no review needed), `name` (code found a ledger the line names; review), `model` (always review), `none` (the model was unavailable),
  `pending` (not mapped yet).
- `shadow_result` / `live_result`: `{created, altered, errors, line_errors, ok, company, vouchers, at}` plus `verified` for the shadow post.

## New ledger (shape)
```json
{"id": 1, "company_id": 1, "name": "Rajesh Traders", "group": "Sundry Creditors",
 "details": {"gstin": "27AAPFU0939F1ZV", "address": ["12 MG Road", "Pune"]},
 "status": "approved", "source": "model", "proposed_by": "ministral-3:8b", "reason": "payment to a supplier",
 "batch_id": 1, "line_no": 2, "approved_by": "CA Mehta", "approved_at": "...",
 "shadow_result": {"ok": true, "created": 1, "already_there": false, "company": "... (Shadow)"}, "live_result": null}
```
- `details` keys: `gstin` (checked), `gst_registration_type`, `pan`, `address` (list of lines), `state`, `country`,
  `pincode`, `bank_holder`, `bank_account`, `bank_ifsc`, `bank_name`, `bank_branch`.
- In the batch view: each line has `new_ledger: {id, status, group}` or `null`; the batch has `new_ledgers` (those its
  lines use) and `summary.new_ledgers_pending`. `shadow_result` and `live_result` gain `ledgers`: one result per ledger.
- Check code `new_ledger_pending` (error): a line uses a proposal the CA hasn't approved.

## Audit mode: journal testing

All routes need a signed-in session. **Access keys are refused with 403 on `/journal-testing/*`**, even for GET.
Runs load in the background (poll `GET /journal-testing/runs/{id}`; `status` is `loading`, `loaded`, `tested` or `failed`).
Money is a string with two decimals. Errors are `{detail, problems[]}`.

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/journal-testing/tests` | | the 18 tests: `{id, name, definition, needs[], population, parameters[], rules_version}` |
| GET | `/journal-testing/presets` | | `{uk, india, other}`: `{weekend_days, holidays[], timezone, currency}` |
| GET | `/journal-testing/sources` | | `{file, tally, quickbooks}`: which sources are switched on |
| POST | `/journal-testing/preview` | multipart `gl_file`, `date_order?`, `jurisdiction?`, `column_map?` | what Entryloc understood of the header; when columns can't be found it returns `needs_mapping: true`, the file's `header`, and `required_roles`, and the upload takes the chosen `column_map` |
| GET | `/journal-testing/runs?company_id=` | | runs, newest first |
| POST | `/journal-testing/runs` | `{company_id, source: "tally"\|"quickbooks", period_start, period_end, jurisdiction}` | 202 run. 409 if the client's software differs, the period crosses a financial year end, or the source isn't switched on |
| POST | `/journal-testing/runs/upload` | multipart `gl_file`, `tb_file?`, `period_start`, `period_end`, `jurisdiction`, `company_id?`, `client_label?`, `date_order?`, `column_map?` (JSON), `allow_duplicate?` | 202 run. 409 if the same files were loaded before; 413 over 100 MB |
| POST | `/journal-testing/sample` | `{variant: "main"\|"incomplete"\|"unbalanced"}` | 201 run (tested, or loaded for the incomplete variant) |
| GET | `/journal-testing/runs/{id}` | | the run: status, progress, completeness, tests, explain counts, fingerprints |
| GET | `/journal-testing/runs/{id}/completeness` | | `{summary, accounts[]}` with opening, movements, rebuilt and the client's closing |
| GET / PUT | `/journal-testing/runs/{id}/accounts` | PUT `{classes: {key: class}}` | the accounts with their classes |
| PUT | `/journal-testing/runs/{id}/parameters` | `{params: {...}}` | the run; 400 for a bad value |
| POST | `/journal-testing/runs/{id}/test` | `{override_reason?}` | the run. 409 while the books aren't shown complete (give a reason of 10+ characters), or while an explain job is running |
| GET | `/journal-testing/runs/{id}/exceptions?test_id=&offset=&limit=` | | `{total, rows[]}` with facts and each explanation |
| GET | `/journal-testing/runs/{id}/journals/{key}` | | one journal with its lines and the tests that flagged it |
| POST | `/journal-testing/runs/{id}/explain` | `{limit?}` (1 to 2000, default 300) | 202. 409 if already running; 503 if no model is configured |
| GET | `/journal-testing/runs/{id}/workpaper.xlsx` | | the Excel working paper (download) |
| GET | `/journal-testing/runs/{id}/validation` | | sample runs only: `{variant, passed, matched, total, items[]}` |

The activity log gets `jt_run_created`, `jt_data_loaded`, `jt_completeness`, `jt_load_failed`, `jt_classes_changed`,
`jt_params_changed`, `jt_completeness_override`, `jt_tests_run`, `jt_workpaper_exported` and, with actor `ai`,
`jt_explain_started`, `jt_explanation` (one per model call, with the prompt's SHA-256 and the output) and `jt_explain_finished`.

## Reconciliation: GST and UK VAT

Same rules as audit mode: a signed-in session, **403 for access keys on `/reconciliations/*`**, money as strings with two
decimals, errors as `{detail, problems[]}`. A run matches in the background (poll `GET /reconciliations/{id}`; `status` is
`loading`, `done` or `failed`). Reconciliation is a report: nothing is written to any books or sent anywhere.

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/reconciliations/sources` | | `{file, tally, quickbooks}`: which live sources are switched on |
| POST | `/reconciliations/gst` | multipart `gstr2b_file` (.json/.xlsx), `books_source` (`file`\|`tally`), `books_file?`, `books_from?`, `books_to?` (default: the 2B month), `company_id?`, `client_label?`, `tolerance?` (0 to 10, default 1.00), `allow_duplicate?` | 202 run. 400 for a file that isn't a GSTR-2B or purchase register; 409 for a duplicate, or `tally` when it isn't switched on |
| POST | `/reconciliations/vat` | multipart `period_start`, `period_end`, `boxes` (JSON `{box1..box9}`) or `boxes_file` (.csv `box,value` / MTD .json), `ledger_source` (`file`\|`quickbooks`), `gl_file?`, `company_id?`, `client_label?`, `tolerance?`, `allow_duplicate?` | 202 run |
| POST | `/reconciliations/sample` | `{kind: "gst"\|"vat"}` | 201 run (done) |
| GET | `/reconciliations?company_id=&kind=` | | runs, newest first |
| GET | `/reconciliations/{id}` | | `{kind, status, progress, summary, problems[], params, bucket_counts, probable_open, sources[], explain, input_fingerprint, results_fingerprint, is_sample, ...}` |
| GET | `/reconciliations/{id}/items?bucket=&offset=&limit=` | | `{total, rows[]}`; GST buckets `MATCHED`, `AMOUNT_DIFFERS`, `IN_BOOKS_NOT_IN_2B`, `IN_2B_NOT_IN_BOOKS`, `PROBABLE_MATCH`, `GSTIN_MISMATCH`, `DUPLICATE_IN_BOOKS`, `DUPLICATE_IN_2B`; VAT buckets `BOX`, `SETTLEMENT`, `UNCLASSIFIED`, `NO_VAT` |
| POST | `/reconciliations/{id}/items/{n}/decision` | `{decision: "confirm"\|"reject", note?}` | the item. 409 unless it is an undecided probable match |
| GET / PUT | `/reconciliations/{id}/vat-accounts` | PUT `{accounts: [key]}` | VAT runs: the accounts, or the run recalculated |
| POST | `/reconciliations/{id}/explain` | `{limit?}` (1 to 2000, default 300) | 202. 409 if running; 503 if no model is configured |
| GET | `/reconciliations/{id}/report.xlsx` | | the Excel report (download) |
| GET | `/reconciliations/{id}/validation` | | sample runs only: `{passed, matched, total, items[]}` |

Activity-log actions: `recon_run_created`, `recon_loaded`, `recon_matched`, `recon_item_decided`,
`recon_vat_accounts_changed`, `recon_load_failed`, `recon_report_exported` and, with actor `ai`, `recon_explain_started`,
`recon_explanation` (one per model call, with the prompt's SHA-256 and the output) and `recon_explain_finished`. The
reconciliation version is `rc-1`.

## Errors
Every error is `{"detail": "...", "problems": ["..."]}`. `problems` lists what to fix, e.g. `"line 4: no ledger: ..."`.
- `400`: bad input (unreadable file, unknown ledger, missing `confirm`)
- `404`: not found
- `409`: not allowed in the batch's current state (e.g. approving before the shadow post)
- `503`: Ollama or TallyPrime isn't reachable on this PC

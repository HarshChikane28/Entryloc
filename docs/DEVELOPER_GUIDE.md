# Entryloc developer guide

For people who change Entryloc's code. If you only want to use the app, read the [user guide](USER_GUIDE.md).

Commands are Windows PowerShell, run from the repo root (`D:\ca-ai\repo`) unless a line says otherwise.

## 1. What Entryloc is

Entryloc is local-first AI bookkeeping for accountants. A person drops in a bank statement. Entryloc suggests which ledger each line belongs to, builds the entries, checks them, and puts them in TallyPrime. A person approves before anything touches the real books.

It has two parts:

- **The engine.** A Python FastAPI service in `src/ca_ai`. It listens on `127.0.0.1:8765` only.
- **The desktop app.** React and TypeScript in `desktop/`, wrapped in a Tauri 2 window.

The AI model is Ministral 3 8B, run by Ollama on the same PC. Any OpenAI-compatible local server also works (see [BRING_YOUR_OWN_MODEL.md](BRING_YOUR_OWN_MODEL.md)).

TallyPrime is the main target. A QuickBooks Online connector also exists. It is sandbox only. From the command line it can connect, list accounts and post a test entry. In the app you can add a QuickBooks client and review its statements. Posting to QuickBooks from the app is not built; those endpoints answer 409.

### The safety design

Read this before you change anything. These rules are the product.

1. **The model suggests. Code acts.** The model picks a ledger from a list or calls a typed tool. It never writes XML, never builds a voucher and never talks to Tally. Code builds every entry (`vouchers.py`), does every sum with exact decimals (`money.py`) and runs every check (`checks.py`). The model's own confidence is not asked for and not trusted. Every line the model maps is flagged for review.
2. **Copy company first.** Entries go to a copy of the client's company in TallyPrime (called the "shadow" company in code). Tally accepts or refuses each voucher there. Only a batch that is fully in the copy can be approved.
3. **A signed-in person approves.** Approval and posting to the real books need a signed-in user. Posting live also needs `confirm: true`.
4. **Local only.** `require_loopback` in `config.py` refuses any URL that is not `localhost`, `127.0.0.1` or `::1`. It is applied to the Ollama, model and Tally addresses when `Settings` is built. The HTTP opener (`LOCAL_OPENER`) uses no proxies and follows no redirects. The one exception is Intuit, for QuickBooks (`quickbooks.py`).
5. **Tamper-evident log.** `audit.py` writes a hash-chained JSONL file. Each entry holds the hash of the one before. `python -m ca_ai verify-log` checks the chain. Editing or deleting an entry breaks it.
6. **Sign-in for every call.** A middleware in `api.py` rejects every request without a valid session, except `/health` and `/auth/*` (plus `/docs` and `/openapi.json`). The list is `PUBLIC_PATHS`.
7. **The reviewer is the signed-in user.** Request models that record who acted inherit from `Signed`. Its validator replaces the `reviewer` field with the signed-in user's display name, whatever the request says. Nobody can act under another name.

## 2. Architecture

### The flow of a statement

```
import  ->  map  ->  review  ->  checks  ->  write to copy  ->  approve  ->  post live
```

| Step | What happens | Where |
|---|---|---|
| Import | A bank CSV or Excel file becomes clean lines. The header is found, wrapped narrations are joined, every running balance is checked. | `statements.py`, `tables.py`; `Service.create_batch` |
| Map | Confirmed rules first, then the model. The model's answer is a JSON enum of the client's ledger names, plus `ASK CA` and `NEW LEDGER`. A name the model invents is rejected. | `mapping.py`, `memory.py`; `Service.map_batch` |
| Review | A person accepts or changes each model choice. A decision becomes a rule and an example for next time. A model-proposed new ledger must appear in its statement line. | `Service.review_line`, `memory.py`, `new_ledgers.py` |
| Checks | Errors block posting to the copy. "Review" items block approval. Warnings block nothing. | `checks.py`, `Service._checks` |
| Write to copy | Code builds Payment, Receipt and Contra vouchers, numbers them, and sends XML to the copy company. | `vouchers.py`, `numbering.py`, `tally.py`; `Service.post_shadow` |
| Approve | Only a batch with status `shadow_posted` and no open errors. | `Service.approve` |
| Post live | Only an `approved` batch, with `confirm=true`. | `Service.post_live` |

A batch moves through `proposed`, `shadow_posted` and `approved` before it is posted live. `Service` in `service.py` is the one place that moves it. The API is a thin layer over it.

There is a second path: **jobs** (`jobs.py`, `bench/`). A job takes a Tally import sheet. The model calls typed Tally tools, and every call goes to the copy company only, behind guards (`guards.py`). A person approves, then the job posts to the real books. Run it with `python -m ca_ai job ...` or from the app.

### The LLM protocol and providers (`llm.py`)

The engine only needs this:

```python
class LLM(Protocol):
    model: str
    def chat(self, messages, *, schema=None, tools=None, max_tokens=512) -> ChatReply: ...
```

`ChatReply` holds `content`, `tool_calls` and `stats`. Two providers implement it, listed in `PROVIDERS`:

- `ollama`: `OllamaLLM`, Ollama's own API.
- `openai`: `OpenAICompatLLM`, any server on this PC that speaks the OpenAI chat API.

`make_llm(provider, url, model)` builds one. Per-model sampling settings live in `PROFILES`. The model choice comes from the environment (`CA_AI_MODEL_PROVIDER`, `CA_AI_MODEL_URL`, `CA_AI_MODEL`, `CA_AI_MODEL_API_KEY`). A choice saved from the app goes in `<data dir>\model.json` and wins over the environment.

### The agent and tool registry (`agent.py`, `tools.py`)

A `Tool` has a name, a description, a Pydantic model for its arguments, a function and an **effect**:

| Effect | Meaning |
|---|---|
| `read` | Reads Entryloc's data. Runs straight away. |
| `compute` | Pure calculation (the default). Runs straight away. |
| `propose` | Changes nothing. Returns a proposal that a person approves in the app. |
| `sandbox` | Writes only to a test or copy company. |

`ToolRegistry` holds the tools and validates the model's arguments before calling one. `Agent.run` loops: the model chooses a tool, code runs it, the result goes back. Every call is written to the audit log. Worked examples in `src\ca_ai\teach\tool_examples.json` teach the model how to use the tools. The most relevant ones are put in the prompt. `tools.py` has the built-in tools (calculator, GST split and tax, GSTIN check, ledger search).

### Ask Entryloc (`chat.py`)

A read-only chat over one client's data and over the app's own help.

- Every tool is `read` or `compute`. A test checks this (`tests\test_chat.py`).
- Tools: `list_statements`, `find_entries`, `ledger_totals`, `statement_summary`, `search_activity`, `learned_rules`, `model_status`, `app_help`, plus `calculate` and `find_ledger` from the built-ins.
- `app_help` searches `teach\app_help.md` and `docs\USER_GUIDE.md`. The user guide is read at question time, so a changed guide reaches the chat without a restart. `CA_AI_USER_GUIDE` can point to another copy.
- Any figure in an answer that appears in no tool result and not in the question is flagged as unverified (`unverified_figures`).
- The prompt is kept stable so Ollama can reuse its cache. Earlier turns go inside the new question, not as separate messages. `warm_up` reads the prompt before the first question.

### Auth (`auth.py`)

- Users live in the engine's SQLite database on this PC. The first user is created by `POST /auth/setup`, which works only while there are no users.
- Passwords are stored as scrypt hashes (`scrypt$salt$digest`), never as text. Minimum length is 8.
- A session token is random. Only its hash is stored. A session ends after 30 idle minutes, after 12 hours in all, or at sign-out.
- Five wrong passwords in a row lock that name for 60 seconds.
- A password reset needs access to the PC: `python -m ca_ai user reset-password <name>`.
- Sign-in, sign-out, failures and user changes are written to the audit log.

### Clients per software

A client (a `Company` in `store.py`) has `software`: `tally` or `quickbooks` (`SOFTWARE` in `service.py`). For `tally`, the client has a `tally_company` (the real books) and a `shadow_company` (the copy). For `quickbooks`, it has a `quickbooks_realm`. `GET /companies?software=...` filters. Reading ledgers from Tally and posting call `_tally_only`, which answers 409 for a QuickBooks client.

### Audit mode: journal testing (`src\ca_ai\journals\`)

Names: the package is `journals`, its tables start `jt_`, and no module is called `audit*` (that word belongs to the
hash-chained activity log in `audit.py`).

| Module | Job |
|---|---|
| `model.py` | `Dataset`, `Journal`, `Line`, `Account`, `TBRow`; money is `Decimal`, debit-positive; size limits |
| `sources\ledger_file.py` | Reads a general ledger and trial balance from CSV or Excel: header matching, date orders, rejected rows |
| `sources\tally_reader.py`, `qbo_reader.py` | Read TallyPrime (Day Book, a month per request) and QuickBooks (JournalReport, TransactionList, TrialBalance) |
| `sources\guards.py` | `ReadOnlyTally` (Export requests only) and `ReadOnlyQuickBooks` (GET only). Audit code receives these, never the full clients |
| `completeness.py` | Rebuilds closing balances and compares them with the trial balance; `roll_forward` for the year-start rule |
| `rules.py` | The catalogue `TESTS` (JT01 to JT18), parameter checking, `run_tests`, `RULES_VERSION` |
| `presets.py` | Weekend days, bank holidays and time zones for the UK, India and other |
| `fingerprint.py` | SHA-256 of the input and of the results (explanations are not in it) |
| `explain.py` | Model explanations: one call per flagged journal, checked by code, one retry, then withheld |
| `workpaper.py` | The Excel working paper (openpyxl write-only; every text cell is written as text) |
| `runs.py`, `repo.py` | `JournalTesting` (on `Service.journal_testing`) and the database access for the `jt_*` tables |
| `validation.py` | Compares a run of the synthetic pack with `samples\journal_testing\expected_results.json` |

The routes are in `api_journals.py` (`create_router`); `Signed` lives in `api_common.py`. Access keys get 403 on
`/journal-testing` and `/reconciliations`, even to read.

**Add a test.** Add a `TestDef` to `TESTS` in `rules.py` (id, name, definition, the data it `needs`, its parameters)
and a function registered in the runner that returns the exceptions with their `facts`. A test whose data is missing
must return `not_applicable` with a reason, never an empty pass. **Bump `RULES_VERSION`** (for example `jt-2`),
because a run records the version it used and the working paper prints it. If the synthetic pack should show the new
test, plant its exceptions in `scripts\make_validation_pack.py` (an independent list, not the rules), regenerate with
`python scripts\make_validation_pack.py`, and update the pack tests. Add cases to `tests\test_jt_rules.py`.

**Read-only guarantees.** Tests cover that `ReadOnlyTally` refuses `Import Data`, `IMPORTDATA`, `ACTION=` and
`<TALLYMESSAGE`, that `ReadOnlyQuickBooks` refuses anything but GET, and that every request a reader sends is an
Export or a GET. Keep it that way: never give a reader the full client.

**Probes.** `scripts\probe_tally_audit.py` and `scripts\probe_qbo_audit.py` capture the real shapes of Tally's and
QuickBooks' answers (marked PROBE in the spec). Run them by hand on a test company only. Direct reading is switched on
with `CA_AI_AUDIT_LIVE=tally,quickbooks` once a probe has passed. QuickBooks is on by default (its probe passed on Intuit's
sandbox, and audit mode's whole flow ties on the recorded answers in `tests/fixtures/qbo_*_SANDBOX.json`); set
`CA_AI_AUDIT_LIVE=` (empty) to turn it off. Tally is off.

**Reconciliation (`src/ca_ai/recon/`, tables `recon_*`, version `rc-1`).** A report-only feature; it shares audit mode's guards
and nothing in it writes to a ledger. Code, not the model, does all matching.

| Module | Job |
|---|---|
| `gst_match.py` | `GstDoc`, `norm_strict`/`norm_loose`, the four passes (exact key; loose number; GSTIN mismatch; same amounts), the eight buckets, flags, ITC at risk, `summarise_rows`. Both sides are sorted before every pass, so input order never matters. |
| `gstr2b.py` | Portal JSON (`docdata.b2b` and `cdnr`, optional `data` wrapper, floats parsed as `Decimal`); Excel is a beta that finds the header row. Other sections are counted, not reconciled. Note type is read from `ntty`, else `typ` (C or D only). Odd content (negative amounts, no ctin, bad dates, an empty file) is reported in `problems`. |
| `purchase_register.py` | CSV/Excel register with a role-synonym table; unreadable rows are listed and left out. |
| `tally_purchases.py` | Purchase and Debit Note vouchers from the Day Book. Built, **off** like the Tally audit source. The probe field names (`PARTYGSTIN`, `GSTDUTYHEAD`, `REFERENCE`, `REFERENCEDATE`) are not yet checked against a real company. |
| `uk_vat.py` | Boxes (typed, CSV, MTD JSON), arithmetic checks, journal classification, comparison for boxes 1, 3, 4, 5, 6, 7. |
| `runs.py` | `Reconciliation` (`Service.reconciliation`): start, background match, decisions, VAT accounts, explain, report. |
| `explain.py` | One model call per difference; the text is checked by code (legal-consequence words are added to audit mode's verdict list); the supplier note is built by code, with `[AI paragraph pending]` when the model is down. |
| `report.py`, `validation.py` | The Excel report (every cell is text; `safe_text`), and the check against `samples/reconciliation/expected_results.json`. |

Samples are made by `scripts/make_recon_samples.py` from its own case list (not by running the matcher); a test
regenerates them and compares. A probable match is never counted as matched until a person confirms it; rejecting one adds
the books side to ITC at risk. The Tally source stays off until a probe passes on a test company.

**Tally live reading: not yet (decision D8, release 0.3.0).** The probes of 2026-12-18 showed that TallyPrime answers a
Trial Balance export only group-wise: nested groups (sub-groups double-count inside their parents), group rows with
separate Dr and Cr totals, and, even with opening-balance flags, no ledger rows. The test company also has opening balances
that don't balance (Tally's "Difference in opening balances"). The reader therefore refuses such an answer with "upload a
trial balance file instead" rather than mis-tie; both real answers are kept as refused fixtures
(`tests/fixtures/tally_trialbalance_groupwise*_SYNTHETIC.xml`). Next approach to try later: tie at primary-group level
(each primary group's Day Book movement against its closing figure) and report "Difference in opening balances" as a
finding instead of a refusal. Uploaded general ledger and trial balance files work for Tally clients meanwhile.

**Tally must never be sent a period-bounded Ledger collection that fetches `CLOSINGBALANCE`.** On 2026-12-18 that request
made TallyPrime stop answering for over ten minutes. The Tally reader asks only for: the company list, ledger names and
groups (no period, no balances), the Day Book one month at a time, and one Trial Balance report for the period (the
source of opening and closing balances, independent of the Day Book). The probe sends one small request at a time with a
short timeout and stops at the first one that doesn't answer. The fake Tally in `tests/conftest.py` fails any test that
sends the dangerous request. Live Tally reading stays off until the new probe passes on a test company.

**Tests.** `tests\test_jt_*.py`. `conftest.py` has an autouse guard: no test may open a connection to anything but this
PC, and `fake_tally.audit_books` answers the Day Book and ledger-balance reads. Fixtures in `tests\fixtures\` are
synthetic and labelled so.

## 3. Repo layout

| Path | What is in it |
|---|---|
| `src\ca_ai\` | The engine |
| `src\ca_ai\api.py` | FastAPI app: routes, sign-in middleware, `Signed` models |
| `src\ca_ai\service.py` | The workflow: batches, review, checks, copy, approve, post live, model choice |
| `src\ca_ai\store.py` | SQLite storage (clients, batches, lines, rules, jobs, new ledgers) |
| `src\ca_ai\auth.py` | Users, sessions, scrypt, lockout |
| `src\ca_ai\audit.py` | Hash-chained audit log |
| `src\ca_ai\config.py` | `Settings`, `require_loopback`, the no-proxy opener |
| `src\ca_ai\llm.py` | `LLM` protocol, Ollama and OpenAI-compatible providers |
| `src\ca_ai\agent.py`, `tools.py` | Tool registry, tool effects, the agent loop, built-in tools |
| `src\ca_ai\chat.py` | Ask Entryloc |
| `src\ca_ai\mapping.py`, `memory.py` | Ledger mapping, rules and examples learned from decisions |
| `src\ca_ai\checks.py` | Checks that run before posting |
| `src\ca_ai\tally.py`, `vouchers.py`, `numbering.py` | TallyPrime XML over HTTP, voucher building, voucher numbers |
| `src\ca_ai\new_ledgers.py`, `ledgers.py` | Proposed and approved new ledgers; the ledger list |
| `src\ca_ai\statements.py`, `sheet_import.py`, `tables.py` | Reading bank statements and Tally import sheets |
| `src\ca_ai\jobs.py`, `guards.py`, `bench\` | Model-driven jobs on a Tally import sheet |
| `src\ca_ai\quickbooks.py` | QuickBooks Online connector (sandbox) |
| `src\ca_ai\money.py`, `gst.py`, `calculator.py` | Exact money, GST, GSTIN check |
| `src\ca_ai\llm.py`, `model_check.py`, `report_card.py`, `evaluate.py` | Model checks and scoring |
| `src\ca_ai\teach\` | `app_help.md` and `tool_examples.json` shown to the model |
| `src\ca_ai\__main__.py` | The command line |
| `tests\` | pytest suite (`conftest.py` has the fixtures); `model_test.py` is a benchmark, not a unit test |
| `desktop\src\` | The React app: `App.tsx`, `api.ts` (typed API client), `screens\`, `components\` |
| `desktop\src-tauri\` | The Tauri 2 shell and its config (`tauri.conf.json`) |
| `desktop\dev-api.ps1` | Starts the engine on a copy of demo data for front-end work |
| `docs\` | `API.md`, `BRING_YOUR_OWN_MODEL.md`, `USER_GUIDE.md`, this guide |
| `plugins\entryloc\` | A read-only Claude plugin (MCP) that reads from the running app |
| `scripts\` | Helper scripts (QuickBooks sandbox, job runs) |
| `data\` | Local app data. Git-ignored. Never commit it. |

## 4. Dev setup

You need:

- Python 3.11 or later.
- Node.js and npm, for `desktop`.
- Rust, only if you build or run the Tauri window.
- Ollama with a model, only if you want a real model (tests never need it).

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev,excel]"
cd desktop
npm install
cd ..
```

### Run the engine

Point it at a test data folder. **Never use a folder with real client data.**

```powershell
$env:CA_AI_DATA_DIR = "D:\ca-ai\runs\my-test-data"
.venv\Scripts\python -m ca_ai serve
```

The API is at `http://127.0.0.1:8765`, with interactive docs at `/docs`.

`desktop\dev-api.ps1` does the same on a copy of the demo data at `D:\ca-ai\runs\frontend-dev\data`.

Settings (environment variables): `CA_AI_DATA_DIR` (default `.\data`), `CA_AI_MODEL` (default `ministral-3:8b`), `CA_AI_OLLAMA_URL`, `CA_AI_TALLY_URL` (default `http://127.0.0.1:9000`), `CA_AI_TALLY_EDUCATIONAL` (`1` or `0`), `CA_AI_MODEL_KEEP_ALIVE` (default `30m`), `CA_AI_MODEL_PROVIDER`, `CA_AI_MODEL_URL`, `CA_AI_MODEL_API_KEY`. All URLs must be on this PC.

### Run the desktop app

In a second PowerShell window:

```powershell
cd desktop
npm run dev      # the app in a browser tab, at http://127.0.0.1:5173
npm run app      # the Tauri window (needs Rust)
```

`npm run app` runs `tauri dev`, which starts `npm run dev` itself. In both cases the app talks to the engine at `http://127.0.0.1:8765`, so start the engine first.

**First run:** a fresh data folder has no users, so the app asks you to create the first one. After that everyone signs in.

### The command line

`python -m ca_ai <command>`:

| Command | What it does |
|---|---|
| `serve [--port 8765]` | Run the local API |
| `eval --data <folder> [--learn] [--runs N]` | Score ledger mapping on a golden set (`ledgers*.csv` and `bank_lines*.csv` with a `correct_ledger` column) |
| `model list` / `model check` | List a model server's models, or check that a model works with Entryloc |
| `report-card --data <folder>` | Compatibility check, golden-set mapping and speed for a model |
| `verify-log` | Check the audit log's hash chain |
| `job run --tally "<company>" --copy "<copy>" --file <sheet.xlsx>` | The model works a Tally import sheet into the copy company |
| `job show <id>`, `job approve <id> --by "<name>"`, `job post-live <id> --by "<name>" --confirm` | Review, approve and post a job |
| `qb connect`, `qb status`, `qb accounts`, `qb create-account`, `qb post-test`, `qb disconnect` | QuickBooks Online, sandbox only (app keys in `~\.entryloc`) |
| `user list`, `user add <name>`, `user reset-password <name>` | Users on this PC; asks for the password |

`eval`, `model`, `report-card` and `job` run a real model. Run them only on test data.

## 5. Calling the API from a script

Sign in, keep the token, send it on every call:

```powershell
$base = "http://127.0.0.1:8765"
$login = Invoke-RestMethod -Method Post -Uri "$base/auth/login" -ContentType "application/json" `
  -Body (@{ username = "jane"; password = "your-test-password" } | ConvertTo-Json)
$h = @{ Authorization = "Bearer $($login.token)" }
Invoke-RestMethod -Uri "$base/companies" -Headers $h
```

On a fresh data folder, call `POST /auth/setup` (same body plus `display_name`) once to create the first user.

Errors come back as `{"detail": "...", "problems": [...]}`. A missing or expired session gives 401. The full list of endpoints is in [API.md](API.md).

## 6. Tests

```powershell
.venv\Scripts\python -m pytest -q
```

At the time of writing: **183 passed** in about a minute.

The tests need no Ollama and no TallyPrime. `tests\conftest.py` gives you:

- `FakeLLM`: answers with a function you write of `(messages, schema, tools)`, and records every call. `keyword_mapper(rules)` builds a simple scripted mapper.
- `fake_tally`: a fake TallyPrime XML server on a free local port. It records every request in `.requests` and has settings for voucher numbering, loaded companies and ledger exports.
- `make_service`: builds a `Service` on a temporary data folder with your `FakeLLM` and the fake Tally.
- `signed_in(client)`: creates the first user (or signs in) and sets the `Authorization` header on a test client.

An API test looks like this:

```python
from fastapi.testclient import TestClient
from conftest import signed_in
from ca_ai.api import create_app

def test_something(make_service):
    client = signed_in(TestClient(create_app(make_service())))
    assert client.get("/companies").status_code == 200
```

Look at `tests\test_api.py` and `tests\test_auth.py` for full examples.

The desktop checks:

```powershell
cd desktop
npm run build    # type-checks (tsc --noEmit), then builds with Vite
npm test         # vitest
```

## 7. How to

### Add a read-only chat tool

1. In `chat.py`, add a Pydantic arguments class. Give each field a `Field(description=...)`, because the model reads it.
2. Add a method on `ChatData` that reads from `self.store` and returns a small dict. Cap rows at `MAX_ROWS` and include totals that cover every match.
3. Register it in `ChatData.tools()` with `effect="read"`. A chat tool must never be `propose` or `sandbox`. The test in `tests\test_chat.py` fails if it is.
4. Treat text from statements as data. Never put it where the model could read it as an instruction.
5. If the answer holds numbers, they must come from the tool result. Otherwise they are flagged as unverified.
6. Add a worked example to `teach\tool_examples.json` if the model picks the tool badly.
7. Add a test with `FakeLLM`.

### Add a model provider

Read [BRING_YOUR_OWN_MODEL.md](BRING_YOUR_OWN_MODEL.md) first. In short:

1. Write a class in `llm.py` with `model` and `chat(...)` that returns a `ChatReply`. Call the server through `LOCAL_OPENER` and `require_loopback`.
2. Add it to `PROVIDERS` (with its label, default URL and hint) and to `MODEL_PROVIDERS` and `DEFAULT_MODEL_URLS` in `config.py`.
3. Add the choice to the `--provider` options in `__main__.py`.
4. Test it in `tests\test_model_providers.py` against a fake local server. Do not run a real model in tests.

### Add a check

1. Add the rule in `run_checks` in `checks.py`. Pick a severity: `error` blocks posting to the copy and approval, `review` blocks approval only, `warning` blocks nothing.
2. Give it a short `code` and a message a person can understand.
3. If it needs new data, pass it in from `Service._checks`.
4. Add a case to `tests\test_tally_vouchers_checks.py`.
5. If the app should show the code in a special way, look in `desktop\src\screens\Review.tsx`.

### Add an API endpoint

1. Put the logic in `Service` (`service.py`), not in the route. Raise `WorkflowError(message, status)` for a refusal.
2. Add the route in `create_app` in `api.py`.
3. **Sign-in is automatic.** The middleware covers every route that is not in `PUBLIC_PATHS`. Do not add a route to that set unless the sign-in screen needs it.
4. If the request records who did something (a review, an approval, a setting), make its model inherit from `Signed` and give it a `reviewer: str = ""` field. Then use `body.reviewer`. Never trust a name from elsewhere in the request. Plain `BaseModel` is for requests that are not a person's decision.
5. Write anything meaningful to the audit log.
6. Add the types and call to `desktop\src\api.ts`.
7. Document it in [API.md](API.md).
8. Test it with `signed_in`. Also test that it answers 401 without a session.

## 8. Data and privacy rules for contributors

- **Never commit client data.** No real statements, ledgers, company names, GSTINs or bank details. `data\` is git-ignored. Keep it that way.
- **Synthetic test data must be labelled** as synthetic, in the file name or a header row. Use neutral or UK-familiar names, for example Jane Smith or Northgate Trading Ltd.
- **Never run a model inside a test.** Use `FakeLLM`. Real model runs belong in `eval`, `report-card` and `tests\model_test.py`, on synthetic data.
- **The engine talks only to localhost.** The exceptions are Intuit, for the QuickBooks connector, and nothing else. Do not add a library that phones home, a cloud model, analytics or crash reporting. New outbound URLs go through `require_loopback`.
- **Do not log secrets or client text carelessly.** QuickBooks tokens are never shown or logged. Bank narrations are data, not instructions.
- **Do not weaken the safety rules** in section 1 without a written decision from the product owner.

## 9. Packaging the installer

The Windows installer is built with Tauri from the `desktop` folder:

```powershell
cd desktop
npm run app:build
```

This runs `npm run build` (type-check and Vite build), then bundles an NSIS installer. The output is in `desktop\src-tauri\target\release\bundle\nsis`. The bundle target is set in `desktop\src-tauri\tauri.conf.json` (`bundle.targets`). You need Rust installed.

### The engine inside the installer

The installer ships the engine too, so accountants never need Python:

1. Build the engine (once per code change). This uses PyInstaller (installed in the venv) and writes a folder
   `desktop\src-tauri\engine\entryloc-engine\` (`entryloc-engine.exe` plus its files, about 30 MB). The folder is
   not in git.
   ```powershell
   powershell -ExecutionPolicy Bypass -File packaging\build_engine.ps1
   ```
2. Build the installer: `cd desktop; npm run app:build`. `tauri.conf.json` (`bundle.resources`) copies the engine
   folder into the app.

How it runs:
- `packaging\engine_main.py` is the engine's entry point. It keeps data in `CA_AI_DATA_DIR` if set, otherwise
  `%LOCALAPPDATA%\Entryloc\data`; writes its output to `engine.log` there (there is no console); and points Ask
  Entryloc at the user guide bundled inside the engine.
- `desktop\src-tauri\src\lib.rs` starts `entryloc-engine.exe` (no window) when the app opens, unless something
  already answers on 127.0.0.1:8765 (an engine you started by hand is reused), and stops it when the app closes.
- It's a folder build on purpose: a one-file PyInstaller build runs as two processes, and stopping the app then
  leaves the engine running.
- AI models are not in the installer. The PC needs Ollama with the model (see the user guide), or another local
  model server.

## Where to read next

- [API.md](API.md): every endpoint.
- [BRING_YOUR_OWN_MODEL.md](BRING_YOUR_OWN_MODEL.md): using another model.
- [USER_GUIDE.md](USER_GUIDE.md): what users see.
- `plugins\entryloc\README.md`: the read-only Claude plugin.

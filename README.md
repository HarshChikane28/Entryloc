# ca-ai

Private repo for the CA AI App build. **Synthetic data only: never commit or upload real client data.**

**Using Entryloc for the first time?** See [docs/USER_GUIDE.md](docs/USER_GUIDE.md): setup, your first statement, and what to do when something goes wrong.

**Changing the code?** See [docs/DEVELOPER_GUIDE.md](docs/DEVELOPER_GUIDE.md): architecture, dev setup, tests and how-tos.

## Backend (v0.1)
A local service for the CA's PC: **the model decides, code acts, the shadow company checks, the CA approves.**
It talks only to localhost (Ollama for the model, TallyPrime's XML server for the books), and refuses anything else.

| Part | File | What it does |
|---|---|---|
| Statement import | `src/ca_ai/statements.py` | CSV/Excel bank exports → clean lines; finds the header, joins wrapped narrations, checks every running balance |
| Ledger mapping | `src/ca_ai/mapping.py` | Confirmed rules first, then the model, with the ledger list as a JSON enum (plus "ASK CA"). Model choices are always flagged for review |
| Teaching memory | `src/ca_ai/memory.py` | Each CA decision becomes an example (shown to the model next time) and a rule (applied by code next time); exports fine-tuning JSONL |
| Tool-using agent | `src/ca_ai/agent.py`, `tools.py` | Typed tools (calculator, GST split/tax, GSTIN check, ledger search); worked examples in `src/ca_ai/teach/tool_examples.json` |
| Money and GST | `money.py`, `gst.py`, `calculator.py` | Exact Decimal arithmetic, Indian digit grouping, GSTIN checksum |
| Vouchers and checks | `vouchers.py`, `checks.py` | Payment / Receipt / Contra built in code; checks before any posting |
| Tally connector | `tally.py` | XML over HTTP (port 9000): read ledgers, post vouchers to the shadow company, then to the live company |
| Workflow and storage | `service.py`, `store.py` | Batch states, CA review and approval; SQLite on this PC |
| Audit log | `audit.py` | Hash-chained JSONL of every AI step, review, approval and posting |
| Local API | `api.py` | For the frontend: see [docs/API.md](docs/API.md) |
| Ask Entryloc (chat) | `chat.py`, `teach/app_help.md` | Read-only questions about a client's statements, entries, ledger totals, rules and activity, and about the app; figures the data doesn't have are flagged |
| Model providers | `llm.py`, `model_check.py`, `report_card.py` | Ollama or any OpenAI-compatible server on this PC; compatibility check and report card: see [docs/BRING_YOUR_OWN_MODEL.md](docs/BRING_YOUR_OWN_MODEL.md) |

```bash
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"
.venv\Scripts\python -m pytest
.venv\Scripts\python -m ca_ai serve
.venv\Scripts\python -m ca_ai eval --data D:\ca-ai\testdata --learn --runs 3
```
- `serve` runs the API on `http://127.0.0.1:8765` (docs at `/docs`). Settings: `CA_AI_DATA_DIR` (default `./data`),
  `CA_AI_MODEL` (default `ministral-3:8b`), `CA_AI_OLLAMA_URL`, `CA_AI_TALLY_URL`, `CA_AI_TALLY_EDUCATIONAL` (1/0),
  `CA_AI_MODEL_KEEP_ALIVE` (how long Ollama keeps the model loaded, default `30m`),
  and for your own model `CA_AI_MODEL_PROVIDER` (`ollama`/`openai`), `CA_AI_MODEL_URL`, `CA_AI_MODEL_API_KEY`.
- `model check` and `report-card` test any model on this PC: see [docs/BRING_YOUR_OWN_MODEL.md](docs/BRING_YOUR_OWN_MODEL.md).
- `eval` scores ledger mapping on a golden set (`ledgers*.csv` + `bank_lines*.csv` with a `correct_ledger` column);
  `--learn` simulates a CA correcting as it goes, to measure how much the teaching helps.
- The tests use a scripted stand-in for the model and a fake Tally server, so they need neither Ollama nor TallyPrime.
- Not yet: PDF statements, bill-wise allocations, GST on bank charges, encryption at rest (Phase 5), and checks
  against a real TallyPrime.

## Model test (development step 1)
Runs in GitHub Codespaces on a 4-core / 16 GB machine (set in `.devcontainer/devcontainer.json`).

1. Open the repo in Codespaces. Ollama is installed on first start and runs automatically.
2. Run `bash tests/run_codespace.sh`. It starts Ollama if needed, pulls `ministral-3:8b` and `qwen3.5:9b`, and runs the test.
   (By hand: `ollama pull ministral-3:8b && ollama pull qwen3.5:9b`, then `python3 tests/model_test.py --models ministral-3:8b qwen3.5:9b`.)
3. Logs land in `runs/<UTC time>/`: `run.log`, `results.jsonl`, `summary.md`, `summary.json`.

- Test data: `tests/cases.json` (all made up).
- Per-model settings come from each official model card (see `MODEL_SETTINGS` in `tests/model_test.py`).
- Models are stored in `/tmp/ollama-models` (`OLLAMA_MODELS` in `devcontainer.json`). `/tmp` is the Codespace's temporary disk, which is wiped when the codespace stops, so models don't use up the Codespaces storage allowance. Pull them again after a restart.
- `.devcontainer/Dockerfile` removes the base image's Yarn apt source, because its signing key changed and it breaks `apt-get update`.
- When you're finished, stop the codespace.

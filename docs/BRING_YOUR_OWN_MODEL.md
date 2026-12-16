# Bring your own model

Entryloc ships with **Ministral 3 8B on Ollama**. You can swap in your own model: a different Ollama model, a
fine-tuned one, or any model served by an **OpenAI-compatible server on the same PC** (llama.cpp's `llama-server`,
LM Studio, vLLM, LocalAI, or Ollama's own `/v1` endpoint).

The rules don't change with the model:
- **The model only suggests.** Code checks every answer (ledger names come from the client's list, money is exact,
  entries are built in code), entries go to the copy company first, and nothing reaches the real books until a
  person approves.
- **The model server must be on this PC.** Addresses other than `localhost`, `127.0.0.1` or `::1` are refused
  (`config.require_loopback`), and so are proxies and redirects.

## 1. Point the engine at your model

**In the app:** open **AI model** in the sidebar → pick the server type → type its address → **List the server's
models** → pick one → **Check this model** → **Use this model**. The choice is saved on this PC
(`<data dir>/model.json`), written to the activity log, and kept after a restart. **Back to the default model**
removes it.

**Or with environment variables** (read when the engine starts; the app's saved choice wins over them):

| Variable | Meaning | Default |
|---|---|---|
| `CA_AI_MODEL_PROVIDER` | `ollama` or `openai` (any OpenAI-style server) | `ollama` |
| `CA_AI_MODEL_URL` | the server's address on this PC | `http://127.0.0.1:11434` (ollama), `http://127.0.0.1:8080/v1` (openai) |
| `CA_AI_MODEL` | the model's name on that server | `ministral-3:8b` |
| `CA_AI_MODEL_API_KEY` | only if your local server asks for one (e.g. `vllm --api-key`) | none |

Usual addresses: llama-server `http://127.0.0.1:8080/v1`, LM Studio `http://127.0.0.1:1234/v1`,
vLLM `http://127.0.0.1:8000/v1`, Ollama's OpenAI endpoint `http://127.0.0.1:11434/v1`.

**Or over the API:** `GET /model`, `GET /model/server-models?provider=&url=`, `POST /model/check`, `PUT /model`,
`POST /model/reset` (see [API.md](API.md)).

## 2. Check that Entryloc can use it

```bash
python -m ca_ai model list  --provider openai --url http://127.0.0.1:8080/v1
python -m ca_ai model check --provider openai --url http://127.0.0.1:8080/v1 --model my-model
```

`model check` runs three short tests through the product's own code paths, on a tiny made-up example:

| Check | What it needs from the model and server | Needed for |
|---|---|---|
| answers | a reply to a plain message | everything |
| mapping | one JSON object that matches a JSON schema (the ledger must be one of the listed names) | statement mapping |
| tools | a tool call (OpenAI-style `tool_calls`) instead of a text answer | import jobs (the tool-using agent) |

Structured output: the engine asks for `response_format: json_schema` first. If the server refuses (HTTP 400/422),
it falls back to `json_object`, then to asking for JSON in the prompt, and remembers what worked.

## 3. Score it: the report card

```bash
python -m ca_ai report-card --data path/to/golden --provider openai --url http://127.0.0.1:8080/v1 --model my-model
python -m ca_ai report-card --data path/to/golden --model ministral-3:8b                  # the default, for comparison
python -m ca_ai report-card --data path/to/golden --model my-model --compare runs/report-card-ministral-3-8b-…/summary.json
```

A **golden set** is a folder with `ledgers*.csv` (columns `ledger,group`) and `bank_lines*.csv` (columns
`date,narration,debit,credit,correct_ledger`; write `ASK CA` where a person would have to ask the client). Files with
`TEMPLATE` in the name are ignored. Use synthetic or anonymised data only.

The report card folder (`runs/report-card-<model>-<time>/`) has:
- `report_card.md`: compatibility, then **right / wrong / left for the CA**, and seconds per line, side by side with
  the baseline if you passed `--compare`;
- `summary.json` (pass it to `--compare` later), `lines.jsonl` (every line's answer and why), `check.json`.

"Wrong" is the number to watch: a wrong ledger looks finished. The report also shows answers by source (with
`--product-flow`, lines matched by a rule or a ledger name don't use the model).

By default **every line goes to the model**, so the score is the model's own. `--product-flow` scores the whole
product instead (confirmed rules and ledger-name matching first, the model only for the rest).

Options: `--limit N` (first N lines, for a quick look), `--learn` (the memory learns each right answer as it goes, as
it would with a CA reviewing), `--skip-check`, `--bank-ledger`, `--out`.

## 4. Use it from code

```python
from ca_ai.llm import make_llm

llm = make_llm("openai", "http://127.0.0.1:8080/v1", "my-model", timeout=600, seed=42)
reply = llm.chat([{"role": "user", "content": "Reply with: ready"}], max_tokens=20)
```

Every provider implements the `LLM` interface in `src/ca_ai/llm.py`: a `model` name and
`chat(messages, *, schema=None, tools=None, max_tokens=512) -> ChatReply(content, tool_calls, stats)`, plus
`available()` and `list_models()`. To support another kind of local server, add a class with that shape and register
it in `PROVIDERS` and `make_llm`.

Sampling settings per model family (temperature and so on, from each model's official card) live in `PROFILES` in
`llm.py`; add yours there. OpenAI-style servers get only the standard keys (`temperature`, `top_p`,
`presence_penalty`, `frequency_penalty`); set others (like `top_k` or the context size) on the server itself.

## Tests

`tests/test_model_providers.py` runs a fake OpenAI-style server on localhost: request shape, the JSON-mode fallbacks,
tool-call round trips, the agent and the mapper through the new provider, switching models over the API, the
compatibility check and the report card. No real model is needed.

# ca-ai

Private repo for the CA AI App build. **Synthetic data only: never commit or upload real client data.**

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

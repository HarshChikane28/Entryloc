#!/usr/bin/env bash
# Pull the models and run the head-to-head test inside the Codespace. Synthetic data only.
# Usage: bash tests/run_codespace.sh   (logs land in runs/<UTC time>/)
set -u
cd "$(dirname "$0")/.."
MODELS=(ministral-3:8b qwen3.5:9b)

# Start the Ollama server if it isn't running. setsid keeps it alive after this shell exits.
if ! curl -sf localhost:11434/api/version >/dev/null; then
  OLLAMA_MODELS="${OLLAMA_MODELS:-/tmp/ollama-models}" setsid nohup ollama serve > /tmp/ollama.log 2>&1 < /dev/null &
  for _ in $(seq 1 30); do curl -sf localhost:11434/api/version >/dev/null && break; sleep 1; done
fi
echo "Ollama $(curl -s localhost:11434/api/version)"

for m in "${MODELS[@]}"; do
  log="/tmp/pull-${m//[:\/]/_}.log"
  echo "[$(date -u +%H:%M:%SZ)] pulling $m"
  if ! ollama pull "$m" > "$log" 2>&1; then
    echo "PULL FAILED for $m:"; tail -n 5 "$log"
    echo "RUN_FINISHED status=pull_failed"; exit 1
  fi
done
echo "[$(date -u +%H:%M:%SZ)] pulls done"
ollama list

echo "[$(date -u +%H:%M:%SZ)] starting test"
python3 tests/model_test.py --models "${MODELS[@]}"
status=$?
echo "RUN_FINISHED status=$status"
exit $status

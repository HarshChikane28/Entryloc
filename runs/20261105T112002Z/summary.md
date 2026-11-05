# Model test: ministral-3:8b vs qwen3.5:9b

Run started 20261105T112002Z (UTC). Synthetic data only. Ranked by accuracy, then calculation, then speed. Rule (Harsh, 2026-11-05): best score wins.

## Ranking
| Rank | Model | Accuracy | Calculation | Speed (tokens/s) | Total time |
|---|---|---|---|---|---|
| 1 | `ministral-3:8b` | 100.0% | 87.5% | 4.12 | 616.1 s |
| 2 | `qwen3.5:9b` | 95.0% | 87.5% | 4.64 | 632.7 s |

**Winner by the rule: `ministral-3:8b`**

## Detail
| Model | Mapping | Extraction fields | Invoices fully right | Arithmetic, no tools | Tool test | Prompt tokens/s | Errors |
|---|---|---|---|---|---|---|---|
| `ministral-3:8b` | 10/10 | 24/24 | 3/3 | 3/4 | 3/3 | 43.93 | 0 |
| `qwen3.5:9b` | 9/10 | 24/24 | 3/3 | 3/4 | 3/3 | 15.31 | 0 |

## How the scores are made
- Accuracy = average of ledger mapping % and invoice-field %.
- Calculation = average of arithmetic-without-tools % and tool-test %.
- Speed = generated tokens per second (CPU only). Total time = all test calls after the warm-up.

## Setup
- Environment: {"started_utc": "20261105T112002Z", "ollama_version": "0.40.14", "cpus": 4, "mem_total_gb": 15.6, "python": "3.12.11", "platform": "Linux-6.8.0-1064-azure-x86_64-with-glibc2.36"}
- `ministral-3:8b`: size 6.02 GB, 8.9B, Q4_K_M, capabilities ['completion', 'vision', 'tools'], think=not applicable, settings {'seed': 42, 'num_ctx': 8192, 'temperature': 0.05} (mistralai/Ministral-3-8B-Instruct-2512 card: temperature below 0.1 for production; its SYSTEM_PROMPT.txt is appended, as in the card's examples); system prompt: appended https://huggingface.co/mistralai/Ministral-3-8B-Instruct-2512/resolve/main/SYSTEM_PROMPT.txt (2363 characters); digest 1922accd5827ebe6829e536369195db25eaf664528dc66206d646ea3bb386b71
- `qwen3.5:9b`: size 6.55 GB, 9.0B, Q4_K_M, capabilities ['completion', 'vision', 'tools', 'thinking'], think=False, settings {'seed': 42, 'num_ctx': 8192, 'temperature': 0.7, 'top_p': 0.8, 'top_k': 20, 'presence_penalty': 1.5} (Qwen/Qwen3.5-9B card: non-thinking mode settings); system prompt: none; digest 56671c2ab9385f9cfcb404638e32cd62d88e3501d44822208363c010179a3c90

## Caveats
- One run per item (seed 42) on a small synthetic set: a first signal, not a final verdict.
- Speed is CPU-only on a 4-core Codespace; the laptop and an office box will differ.
- Each model uses its own official sampling settings, so the comparison is "as the maker recommends".

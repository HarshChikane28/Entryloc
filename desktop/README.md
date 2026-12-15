# Entryloc desktop app (frontend)

React + TypeScript + Vite. Talks only to the local backend on `http://127.0.0.1:8765` (see `../docs/API.md`).
Built from `Projects/CA AI App/Notes/Frontend Feature List.md` (vault) and Figma "Entryloc PC App: Layout v1".

## Run (development)
1. Backend on a **copy** of the demo data (never the real `data/` folder):
   `powershell -File desktop\dev-api.ps1` (uses `D:\ca-ai\runs\frontend-dev\data`, a copy of `runs/demo-review/run-04`).
2. App: `npm --prefix desktop run dev`, then open http://127.0.0.1:5173.

`npm run check` (types), `npm test` (money formatting), `npm run build` (→ `dist/`).

## Desktop app (Tauri 2)
Needs Rust (MSVC toolchain) and the Visual Studio 2022 C++ build tools (installed 2026-12-15). WebView2 ships with Windows 11.
- `npm run app`: the app in its own window, with live reload. It starts Vite itself, so stop any other dev server on port 5173 first.
- `npm run app:build -- --no-bundle` → `src-tauri\target\release\entryloc.exe` (the app alone).
- `npm run app:build` → also an NSIS installer in `src-tauri\target\release\bundle\nsis\` (Tauri downloads NSIS the first time).
- The window's content security policy allows network calls **only** to the app itself and `http://127.0.0.1:8765`.
- The backend still has to be started separately (`python -m ca_ai serve`). Bundling it into the app is a packaging task for later.

## Screens (v0.1)
- **Statements**: upload a statement (file + cash/bank ledger), live mapping progress (polls every 2.5 s, desktop
  notification when done), batch history with status colours.
- **Review sheet**: filters (To review, No ledger, New ledger, All), keyboard (↑/↓ move, Enter confirm, L change
  ledger, N new ledger), searchable ledger picker (client ledgers + open new ledgers, never the bank's own ledger),
  "Also mapped N lines" banner, summary bar, checks panel (grouped, click to jump), new-ledgers panel (approve with
  edits / reject), Map again (when the model was down), Write to copy → Approve → Post to real books (second
  confirmation naming the company and voucher count), results, `post_failed` locked in red.
- **Clients & ledgers**: list, add (real + copy company), read ledgers from Tally, upload CSV/Excel, voucher numbering.
- **Activity log**: newest first, search, details, "Check log intact".
- Always: "Reviewing as" (required for every write), status bar (engine, model, TallyPrime, log), COPY (blue) and
  REAL BOOKS (red) labels on every Tally action, money shown exactly in Indian grouping (never parsed as a float).

## Not yet
- Start the backend from the app (packaging), and the installer's signing.
- Should-have screens: Import jobs, Ask Entryloc, learned rules, Home across clients.
- Pixel match with the Figma file (Figma MCP limit reached on 2026-12-15; built from the logged layout and palette).

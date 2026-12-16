// Typed client for the local backend (docs/API.md). Every call goes to 127.0.0.1:8765 only.

export const API_BASE = "http://127.0.0.1:8765";

export type Health = {
  status: string;
  model: string;
  model_provider?: string | null;
  model_running?: boolean | null;
  ollama_running: boolean;
  tally_running: boolean;
  audit_log: unknown;
};

export type ModelProvider = { id: string; label: string; default_url: string; hint: string };

export type ModelInfo = {
  provider: string;
  url: string;
  model: string;
  source: "app" | "environment";
  running: boolean | null;
  models: string[];
  models_error: string | null;
  providers: ModelProvider[];
};

export type ChatAnswer = {
  answer: string;
  finished: boolean;
  seconds: number;
  unverified_figures: string[];
  sources: Array<{ statement_id: number; file: string }>;
  steps: Array<{ tool: string; args: unknown; result: Record<string, unknown> }>;
  model: string | null;
};

export type ModelCheck = {
  provider: string;
  url: string;
  model: string;
  ok: boolean;
  checks: Array<{ name: string; ok: boolean; seconds: number; detail: string }>;
};

export type Company = {
  id: number;
  name: string;
  tally_company: string;
  shadow_company: string;
  created_at: string;
  voucher_numbering: string;
};

export type Ledger = { name: string; group: string; is_cash_or_bank: boolean };
export type NumberingChoice = { choice: string; label: string; available: boolean };

export type BatchStatus = "mapping" | "proposed" | "shadow_posted" | "approved" | "posted" | "post_failed";
export type BatchListItem = { id: number; status: BatchStatus; source_file: string; bank_ledger: string; created_at: string };

export type Source = "rule" | "name" | "model" | "none" | "pending";

export type Line = {
  line_no: number;
  date: string;
  narration: string;
  reference: string;
  drcr: "Dr" | "Cr";
  debit: string;
  credit: string;
  amount: string;
  balance: string;
  ledger: string | null;
  proposed_ledger: string | null;
  source: Source;
  needs_review: boolean;
  reason: string;
  reviewed_by: string | null;
  reviewed_at: string | null;
  voucher_type: string | null;
  voucher_number: string | null;
  new_ledger: { id: number; status: NewLedgerStatus; group: string } | null;
  note?: string | null;
};

export type Severity = "error" | "review" | "warning";
export type Check = { code: string; severity: Severity; message: string; line_no: number | null };

export type PostResult = {
  created: number;
  altered: number;
  errors: number;
  line_errors: Record<string, string> | Array<unknown>;
  ok: boolean;
  company: string;
  vouchers: number;
  at: string;
  verified?: boolean;
  ledgers?: unknown[];
};

export type Summary = {
  lines: number;
  pending: number;
  by_rule: number;
  by_name: number;
  by_model: number;
  without_ledger: number;
  reviewed: number;
  errors: number;
  to_review: number;
  warnings: number;
  new_ledgers_pending?: number;
};

export type NewLedgerStatus = "proposed" | "approved" | "created" | "rejected";
export type NewLedger = {
  id: number;
  company_id: number;
  name: string;
  group: string;
  details: Record<string, unknown>;
  status: NewLedgerStatus;
  source: string;
  proposed_by: string;
  reason: string | null;
  batch_id: number | null;
  line_no: number | null;
  approved_by: string | null;
};

export type Batch = {
  id: number;
  company_id: number;
  status: BatchStatus;
  bank_ledger: string;
  source_file: string;
  created_at: string;
  approved_by: string | null;
  approved_at: string | null;
  shadow_result: PostResult | null;
  live_result: PostResult | null;
  summary: Summary;
  lines: Line[];
  checks: Check[];
  new_ledgers?: NewLedger[];
};

export type AuditEntry = { seq: number; ts: string; actor: string; action: string; details: Record<string, unknown> };

/** Every backend error is {detail, problems[]}; network failures become status 0. */
export class ApiError extends Error {
  constructor(public status: number, public detail: string, public problems: string[] = []) {
    super(detail);
  }
}

async function call<T>(method: string, path: string, body?: unknown, form?: FormData): Promise<T> {
  let res: Response;
  try {
    res = await fetch(API_BASE + path, {
      method,
      headers: body !== undefined ? { "Content-Type": "application/json" } : undefined,
      body: form ?? (body !== undefined ? JSON.stringify(body) : undefined),
    });
  } catch {
    throw new ApiError(0, "Entryloc's engine isn't running on this PC", [
      "Start it with: python -m ca_ai serve (in D:\\ca-ai\\repo)",
    ]);
  }
  const text = await res.text();
  const data = text ? safeJson(text) : null;
  if (!res.ok) {
    const detail = typeof data?.detail === "string" ? data.detail : `Request failed (${res.status})`;
    const problems = Array.isArray(data?.problems) ? data.problems.map(String) : Array.isArray(data?.detail) ?
      data.detail.map((d: { msg?: string; loc?: unknown[] }) => `${(d.loc ?? []).join(".")}: ${d.msg}`) : [];
    throw new ApiError(res.status, detail, problems);
  }
  return data as T;
}

function safeJson(text: string) {
  try {
    return JSON.parse(text);
  } catch {
    return { detail: text };
  }
}

const enc = encodeURIComponent;

export const api = {
  health: () => call<Health>("GET", "/health"),
  chat: (companyId: number, question: string, history: Array<{ role: string; content: string }>) =>
    call<ChatAnswer>("POST", `/companies/${companyId}/chat`, { question, history }),
  chatWarmUp: (companyId: number) => call<{ started: boolean }>("POST", `/companies/${companyId}/chat/warm-up`),
  model: () => call<ModelInfo>("GET", "/model"),
  serverModels: (provider: string, url: string) =>
    call<{ provider: string; url: string; running: boolean; models: string[]; error?: string }>(
      "GET", `/model/server-models?provider=${encodeURIComponent(provider)}&url=${encodeURIComponent(url)}`),
  checkModel: (body?: { provider: string; url: string; model: string }) => call<ModelCheck>("POST", "/model/check", body ?? {}),
  setModel: (body: { provider: string; url: string; model: string; reviewer: string }) => call<ModelInfo>("PUT", "/model", body),
  resetModel: (reviewer: string) => call<ModelInfo>("POST", "/model/reset", { reviewer }),
  companies: () => call<Company[]>("GET", "/companies"),
  createCompany: (name: string, tally_company?: string, shadow_company?: string) =>
    call<Company>("POST", "/companies", { name, tally_company: tally_company || undefined, shadow_company: shadow_company || undefined }),
  numberingChoices: () => call<NumberingChoice[]>("GET", "/voucher-numbering"),
  setNumbering: (id: number, voucher_numbering: string, reviewer: string) =>
    call<Company>("PUT", `/companies/${id}/voucher-numbering`, { voucher_numbering, reviewer }),
  ledgers: (id: number) => call<Ledger[]>("GET", `/companies/${id}/ledgers`),
  syncLedgers: (id: number) => call<{ count: number }>("POST", `/companies/${id}/ledgers/sync`),
  uploadLedgers: (id: number, file: File) => {
    const f = new FormData();
    f.append("file", file);
    return call<{ count: number }>("POST", `/companies/${id}/ledgers/upload`, undefined, f);
  },
  batches: (id: number) => call<BatchListItem[]>("GET", `/companies/${id}/batches`),
  uploadStatement: (id: number, file: File, bank_ledger: string) => {
    const f = new FormData();
    f.append("file", file);
    f.append("bank_ledger", bank_ledger);
    return call<Batch>("POST", `/companies/${id}/batches`, undefined, f);
  },
  batch: (id: number) => call<Batch>("GET", `/batches/${id}`),
  /** Starts mapping again in the background (lines still without a ledger); poll GET /batches/{id}. */
  remap: (id: number) => call<{ batch_id: number; mapping: string }>("POST", `/batches/${id}/map`),
  setLine: (id: number, line: number, ledger: string, reviewer: string, note?: string) =>
    call<{ line: Line; also_mapped: number[] | number }>("PATCH", `/batches/${id}/lines/${line}`, { ledger, reviewer, note: note || undefined }),
  newLedgerFromLine: (id: number, line: number, name: string, group: string, reviewer: string, details?: Record<string, unknown>) =>
    call<{ line: Line; new_ledger: NewLedger }>("POST", `/batches/${id}/lines/${line}/new-ledger`, { name, group, reviewer, details }),
  approveNewLedger: (id: number, reviewer: string, changes: { name?: string; group?: string; details?: Record<string, unknown> }) =>
    call<NewLedger>("POST", `/new-ledgers/${id}/approve`, { reviewer, ...changes }),
  rejectNewLedger: (id: number, reviewer: string, reason?: string) =>
    call<NewLedger>("POST", `/new-ledgers/${id}/reject`, { reviewer, reason }),
  newLedgers: (companyId: number, status?: string) =>
    call<NewLedger[]>("GET", `/companies/${companyId}/new-ledgers${status ? `?status=${enc(status)}` : ""}`),
  postShadow: (id: number) => call<Batch>("POST", `/batches/${id}/post-shadow`),
  approve: (id: number, reviewer: string) => call<Batch>("POST", `/batches/${id}/approve`, { reviewer }),
  postLive: (id: number, reviewer: string) => call<Batch>("POST", `/batches/${id}/post-live`, { reviewer, confirm: true }),
  tallyXmlUrl: (id: number, target: "shadow" | "live") => `${API_BASE}/batches/${id}/tally.xml?target=${target}`,
  audit: (limit = 200, offset = 0) => call<AuditEntry[]>("GET", `/audit?limit=${limit}&offset=${offset}`),
  auditVerify: () => call<{ ok: boolean; problems: string[] }>("GET", "/audit/verify"),
};

/** Tally's ledger groups (the backend accepts these only). */
export const TALLY_GROUPS = [
  "Bank Accounts", "Bank OD A/c", "Branch / Divisions", "Capital Account", "Cash-in-Hand", "Current Assets",
  "Current Liabilities", "Deposits (Asset)", "Direct Expenses", "Direct Incomes", "Duties & Taxes", "Fixed Assets",
  "Indirect Expenses", "Indirect Incomes", "Investments", "Loans & Advances (Asset)", "Loans (Liability)",
  "Misc. Expenses (ASSET)", "Provisions", "Purchase Accounts", "Reserves & Surplus", "Sales Accounts",
  "Secured Loans", "Stock-in-Hand", "Sundry Creditors", "Sundry Debtors", "Suspense A/c", "Unsecured Loans",
];

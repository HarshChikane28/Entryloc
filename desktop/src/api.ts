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

export type Software = "tally" | "quickbooks";

export type Company = {
  id: number;
  name: string;
  tally_company: string;
  shadow_company: string;
  created_at: string;
  voucher_numbering: string;
  software: Software;
  quickbooks_realm: string | null;
};

export type User = { id: number; username: string; display_name: string };
export type UserRow = User & { created_at: string; created_by: string | null };
export type AccessKey = { id: number; name: string; created_at: string; last_used: string | null };
export type NewAccessKey = { key: string; id: number; name: string; saved_to: string | null };
export type QuickBooksSignIn = {
  status: "idle" | "waiting" | "connected" | "failed";
  mode?: "local" | "paste";
  realm_id?: string;
  company?: string;
  error?: string;
};

export type QuickBooksConnection = {
  realm_id: string;
  environment: string;
  access_valid_for_min: number;
  refresh_valid_for_days: number;
  client_id: number | null;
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
  software?: "quickbooks";
  posted?: Record<string, { id: string; doc_number: string; read_back_ok: boolean }>;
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

// The session of whoever signed in. Kept for this window only: closing the app signs out.
const SESSION_KEY = "entryloc.session";
export const session = {
  get: () => sessionStorage.getItem(SESSION_KEY),
  set: (token: string) => sessionStorage.setItem(SESSION_KEY, token),
  clear: () => sessionStorage.removeItem(SESSION_KEY),
};
/** Fired when the engine says the session is no longer valid (timed out, signed out elsewhere). */
export const SIGNED_OUT_EVENT = "entryloc:signed-out";

function authHeaders(): Record<string, string> {
  const token = session.get();
  return token ? { Authorization: `Bearer ${token}` } : {};
}

async function call<T>(method: string, path: string, body?: unknown, form?: FormData): Promise<T> {
  let res: Response;
  try {
    res = await fetch(API_BASE + path, {
      method,
      headers: { ...authHeaders(), ...(body !== undefined ? { "Content-Type": "application/json" } : {}) },
      body: form ?? (body !== undefined ? JSON.stringify(body) : undefined),
    });
  } catch {
    throw new ApiError(0, "Entryloc's engine isn't running on this PC", [
      "Start it with: python -m ca_ai serve (in D:\\ca-ai\\repo)",
    ]);
  }
  const text = await res.text();
  const data = text ? safeJson(text) : null;
  if (res.status === 401 && !path.startsWith("/auth/")) {
    session.clear();
    window.dispatchEvent(new Event(SIGNED_OUT_EVENT));
  }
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

/** For downloads that can't go through call(): the same session header. */
export async function authFetch(path: string): Promise<Response> {
  return fetch(API_BASE + path, { headers: authHeaders() });
}

export const api = {
  health: () => call<Health>("GET", "/health"),
  tallyCompanies: () => call<{ name: string; books_from: string }[]>("GET", "/tally/companies"),
  authStatus: () => call<{ has_users: boolean; user: User | null }>("GET", "/auth/status"),
  setup: (username: string, display_name: string, password: string) =>
    call<{ token: string; user: User }>("POST", "/auth/setup", { username, display_name, password }),
  login: (username: string, password: string) => call<{ token: string; user: User }>("POST", "/auth/login", { username, password }),
  logout: () => call<{ signed_out: boolean }>("POST", "/auth/logout"),
  users: () => call<UserRow[]>("GET", "/users"),
  addUser: (username: string, display_name: string, password: string) =>
    call<User>("POST", "/users", { username, display_name, password }),
  accessKeys: () => call<AccessKey[]>("GET", "/users/me/keys"),
  createAccessKey: (name: string, save_for_plugin: boolean) =>
    call<NewAccessKey>("POST", "/users/me/keys", { name, save_for_plugin }),
  revokeAccessKey: (id: number) => call<{ revoked: boolean; plugin_file_removed: boolean }>("DELETE", `/users/me/keys/${id}`),
  resetPassword: (username: string, new_password: string) =>
    call<{ reset: boolean }>("POST", `/users/${encodeURIComponent(username)}/password`, { new_password }),
  changePassword: (old_password: string, new_password: string) =>
    call<{ changed: boolean }>("POST", "/users/me/password", { old_password, new_password }),
  quickbooksConnections: () => call<{ connected: QuickBooksConnection[]; how_to_connect: string }>("GET", "/quickbooks/connections"),
  quickbooksConnect: () => call<QuickBooksSignIn>("POST", "/quickbooks/connect"),
  quickbooksConnectStatus: () => call<QuickBooksSignIn>("GET", "/quickbooks/connect"),
  quickbooksConnectFinish: (address: string) => call<QuickBooksSignIn>("POST", "/quickbooks/connect/finish", { address }),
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
  companies: (software?: Software) => call<Company[]>("GET", `/companies${software ? `?software=${software}` : ""}`),
  createCompany: (name: string, tally_company?: string, shadow_company?: string) =>
    call<Company>("POST", "/companies", { name, tally_company: tally_company || undefined, shadow_company: shadow_company || undefined }),
  createQuickBooksClient: (name: string, quickbooks_realm: string) =>
    call<Company>("POST", "/companies", { name, software: "quickbooks", quickbooks_realm }),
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
  tallyXmlPath: (id: number, target: "shadow" | "live") => `/batches/${id}/tally.xml?target=${target}`,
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

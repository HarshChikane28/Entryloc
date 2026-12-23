// Typed client for the local backend (docs/API.md). Every call goes to this PC only: 127.0.0.1:8765, or in development
// another port on 127.0.0.1 given as VITE_ENGINE_PORT (to look at the screens against a scratch engine).

const devPort = import.meta.env.DEV ? String(import.meta.env.VITE_ENGINE_PORT ?? "") : "";
export const API_BASE = `http://127.0.0.1:${/^\d{2,5}$/.test(devPort) ? devPort : "8765"}`;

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

// ---- Audit mode (journal testing). Money stays a string; format it with money.ts.
export type JtStatus = "loading" | "loaded" | "tested" | "failed";
export type JtCompletenessStatus = "complete" | "not_complete" | "not_checked";
export type JtTestStatus = "run" | "not_applicable" | "needs_parameter" | "not_run";
export type JtExplainStatus = "idle" | "running" | "done" | "model_down" | "failed";
export type JtCompleteness = {
  status: JtCompletenessStatus;
  reasons: string[];
  accounts_total: number;
  accounts_differ: number;
  total_abs_diff: string;
  debit_total: string | null;
  credit_total: string | null;
  journals_unbalanced: number;
};
export type JtTest = {
  id: string;
  name: string;
  status: JtTestStatus;
  reason: string;
  basis: string;
  population_count: number | null;
  population_value: string | null;
  exception_count: number | null;
  exception_value: string | null;
};
export type JtRun = {
  id: number;
  company_id: number | null;
  client_label: string;
  source: "file" | "sample" | "tally" | "quickbooks";
  source_label: string;
  period_start: string;
  period_end: string;
  jurisdiction: string;
  status: JtStatus;
  progress: { done: number; total: number; label: string };
  capabilities: Record<string, "yes" | "partial" | "no">;
  counts: { journals: number; lines: number; accounts: number; outside_period: number; excluded_flagged: number; rejected_rows: number };
  load_problems: string[];
  rejected_rows: string[];
  completeness: JtCompleteness;
  override: { reason: string; by: string; at: string } | null;
  params: Record<string, unknown>;
  tests: JtTest[];
  explain: { status: JtExplainStatus; done: number; withheld: number; pending: number; stale: number; limit?: number; attempted?: number; message?: string };
  input_fingerprint: string | null;
  results_fingerprint: string | null;
  /** The parameters the current results were produced with (null before the first test run). */
  tested_params: Record<string, unknown> | null;
  /** True when parameters or account classes changed after the tests ran: the results shown are from the earlier settings. */
  results_stale: boolean;
  /** The currency of the books, as the server read it ("" when unknown: amounts show as plain numbers). */
  currency: string;
  rules_version: string;
  engine_version: string;
  is_sample: boolean;
  sample_variant: string | null;
  files: Array<{ role: string; name: string; sha256: string; bytes: number }>;
  error: string | null;
  created_by: string;
  created_at: string;
  tested_at: string | null;
  tested_by: string | null;
};
export type JtRunItem = {
  id: number; client_label: string; source: string; period_start: string; period_end: string; status: JtStatus;
  completeness_status: JtCompletenessStatus; is_sample: boolean; created_at: string; created_by: string;
};
export type JtParamSpec = { name: string; type: string; default: unknown; description: string; minimum: number | null; maximum: number | null; choices: string[] };
export type JtTestDef = { id: string; name: string; definition: string; needs: string[]; population: string; parameters: JtParamSpec[]; rules_version: string };
export type JtPreset = { weekend_days: number[]; holidays: string[]; timezone: string; currency: string };
export type JtAccount = { key: string; name: string; code: string; group: string; cls: string; cls_source: string; lines: number };
export type JtTieRow = {
  account: string; name: string; code: string; cls: string; opening: string | null; movement_dr: string; movement_cr: string;
  rebuilt: string; tb_closing: string; diff: string; ties: boolean; in_tb: boolean;
};
export type JtExplanation = { status: "done" | "withheld" | "pending"; reason: string; evidence: string; problem: string; stale: boolean; source?: string };
export type JtException = {
  test_id: string; journal_key: string | null; subject: string; number: string | null; jtype: string | null;
  posting_date: string | null; entry_date: string | null; entered_by: string | null; narration: string | null;
  value: string; facts: Record<string, unknown>; explanation: JtExplanation;
};
export type JtPreview = {
  columns: Record<string, string>; unmapped: string[]; sample_rows: string[][]; date_order: string | null;
  date_order_assumed: boolean; problems: string[];
  header?: string[]; roles?: string[]; required_roles?: string[]; needs_mapping?: boolean;
};
export type JtJournal = {
  jkey: string; number: string; jtype: string; posting_date: string; entry_date: string | null; entered_by: string | null;
  narration: string; value: string; flagged_by: Array<{ test_id: string; name: string; definition: string }>;
  lines: Array<{ line_no: number; account: string; account_name: string | null; class: string | null; debit: string; credit: string; description: string }>;
};
export type JtValidation = { variant: string; passed: boolean; matched: number; total: number; items: Array<{ what: string; expected: unknown; actual: unknown; ok: boolean }> };
export type JtStartFiles = {
  gl: File; tb: File | null; companyId: number | null; clientLabel: string; periodStart: string; periodEnd: string;
  jurisdiction: string; dateOrder: string; columnMap: Record<string, string> | null; allowDuplicate: boolean;
};

export type ReconKind = "gst_2b" | "uk_vat";
export type ReconDoc = {
  side: string; ref: string; supplier_gstin: string; gstin_valid: boolean; supplier_name: string; doc_type: string; number: string;
  date: string | null; taxable: string; igst: string; cgst: string; sgst: string; cess: string; value: string; pos: string;
  reverse_charge: boolean; itc_available: string | null; itc_reason: string; voucher_no: string; voucher_date: string | null;
};
export type ReconBox = { box: number; description: string; return: string; ledger: string | null; difference: string | null; status: string; how: string };
export type ReconVatJournal = { key: string; number: string; date: string; narration: string; kind: string; value: string; vat_paid?: string };
export type ReconBucket = { count: number; itc_at_risk: string } & Record<string, string | number>;
export type ReconSummary = {
  buckets?: Record<string, ReconBucket>; itc_per_2b?: string; itc_per_books?: string; itc_difference?: string; itc_at_risk?: string;
  itc_pending_review?: string; books_docs?: number; gstr2b_docs?: number; not_reconciled?: Record<string, number>; client_gstin?: string;
  arithmetic?: Array<{ check: string; ok: boolean; message: string }>; arithmetic_ok?: boolean; scheme_note?: string; vat_accounts?: string[];
  vat_account_names?: string[]; differing_boxes?: number[]; informational_boxes?: number[]; currency?: string;
  counts?: { settlements: number; unclassified: number; no_vat: number; vat_lines: number };
};
export type ReconRun = {
  id: number; kind: ReconKind; client_label: string; company_id: number | null; period_label: string; period_start: string; period_end: string;
  status: "loading" | "done" | "failed"; progress: { done?: number; total?: number; label?: string }; summary: ReconSummary; problems: string[];
  error: string | null; params: Record<string, unknown>; bucket_counts: Record<string, number>; probable_open: number;
  sources: Array<{ role: string; kind: string; name: string; sha256?: string; bytes?: number }>;
  explain: { status: string; progress: { limit?: number; attempted?: number; message?: string }; model_configured: boolean };
  input_fingerprint: string | null; results_fingerprint: string | null; is_sample: boolean; recon_version: string; created_at: string; created_by: string;
};
export type ReconRunItem = { id: number; kind: ReconKind; client_label: string; period_label: string; status: string; is_sample: boolean; created_at: string;
  summary: { itc_at_risk?: string; differing_boxes?: number[]; arithmetic_ok?: boolean } };
export type ReconItem = {
  item_no: number; bucket: string; books: (ReconDoc & Partial<ReconBox & ReconVatJournal>) | null; other: ReconDoc | null; diffs: Record<string, string>;
  flags: string[]; itc_at_risk: string; reason: string; decision: string | null; decided_by: string | null; decision_note: string;
  explanation: string; ai_status: string; ai_problem: string; meaning: string; supplier_note: string | null;
};
export type ReconStartGst = { gstr2b: File; books: File | null; booksSource: "file" | "tally"; companyId: number | null; clientLabel: string;
  booksFrom: string; booksTo: string; tolerance: string; allowDuplicate: boolean };
export type ReconStartVat = { periodStart: string; periodEnd: string; boxes: Record<string, string> | null; boxesFile: File | null;
  ledgerSource: "file" | "quickbooks"; gl: File | null; companyId: number | null; clientLabel: string; tolerance: string; allowDuplicate: boolean };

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
  jtTests: () => call<JtTestDef[]>("GET", "/journal-testing/tests"),
  jtPresets: () => call<Record<string, JtPreset>>("GET", "/journal-testing/presets"),
  jtSources: () => call<{ file: boolean; tally: boolean; quickbooks: boolean }>("GET", "/journal-testing/sources"),
  jtRuns: (companyId?: number | null) => call<JtRunItem[]>("GET", `/journal-testing/runs${companyId ? `?company_id=${companyId}` : ""}`),
  jtRun: (id: number) => call<JtRun>("GET", `/journal-testing/runs/${id}`),
  jtPreview: (gl: File, dateOrder: string, jurisdiction: string, columnMap?: Record<string, string> | null) => {
    const f = new FormData();
    if (columnMap && Object.keys(columnMap).length) f.append("column_map", JSON.stringify(columnMap));
    f.append("gl_file", gl);
    f.append("jurisdiction", jurisdiction);
    if (dateOrder) f.append("date_order", dateOrder);
    return call<JtPreview>("POST", "/journal-testing/preview", undefined, f);
  },
  jtStartFiles: (a: JtStartFiles) => {
    const f = new FormData();
    f.append("gl_file", a.gl);
    if (a.tb) f.append("tb_file", a.tb);
    if (a.companyId) f.append("company_id", String(a.companyId));
    if (a.clientLabel) f.append("client_label", a.clientLabel);
    f.append("period_start", a.periodStart);
    f.append("period_end", a.periodEnd);
    f.append("jurisdiction", a.jurisdiction);
    if (a.dateOrder) f.append("date_order", a.dateOrder);
    if (a.columnMap) f.append("column_map", JSON.stringify(a.columnMap));
    if (a.allowDuplicate) f.append("allow_duplicate", "true");
    return call<JtRun>("POST", "/journal-testing/runs/upload", undefined, f);
  },
  jtStartBooks: (companyId: number, source: "tally" | "quickbooks", periodStart: string, periodEnd: string, jurisdiction: string) =>
    call<JtRun>("POST", "/journal-testing/runs", { company_id: companyId, source, period_start: periodStart, period_end: periodEnd, jurisdiction }),
  jtSample: (variant: string) => call<JtRun>("POST", "/journal-testing/sample", { variant }),
  jtCompleteness: (id: number) => call<{ summary: JtCompleteness; accounts: JtTieRow[] }>("GET", `/journal-testing/runs/${id}/completeness`),
  jtAccounts: (id: number) => call<JtAccount[]>("GET", `/journal-testing/runs/${id}/accounts`),
  jtSetClasses: (id: number, classes: Record<string, string>) =>
    call<JtAccount[]>("PUT", `/journal-testing/runs/${id}/accounts`, { classes }),
  jtSetParams: (id: number, params: Record<string, unknown>) => call<JtRun>("PUT", `/journal-testing/runs/${id}/parameters`, { params }),
  jtRunTests: (id: number, overrideReason?: string) =>
    call<JtRun>("POST", `/journal-testing/runs/${id}/test`, { override_reason: overrideReason || undefined }),
  jtExceptions: (id: number, testId?: string, offset = 0, limit = 200) =>
    call<{ total: number; rows: JtException[] }>("GET", `/journal-testing/runs/${id}/exceptions?offset=${offset}&limit=${limit}${testId ? `&test_id=${enc(testId)}` : ""}`),
  jtJournal: (id: number, key: string) => call<JtJournal>("GET", `/journal-testing/runs/${id}/journals/${enc(key)}`),
  jtExplain: (id: number, limit?: number) => call<{ started: boolean; limit: number }>("POST", `/journal-testing/runs/${id}/explain`, { limit }),
  jtWorkpaperPath: (id: number) => `/journal-testing/runs/${id}/workpaper.xlsx`,
  jtValidation: (id: number) => call<JtValidation>("GET", `/journal-testing/runs/${id}/validation`),

  reconSources: () => call<{ file: boolean; tally: boolean; quickbooks: boolean }>("GET", "/reconciliations/sources"),
  reconRuns: (companyId?: number | null, kind?: ReconKind) => {
    const q = [companyId ? `company_id=${companyId}` : "", kind ? `kind=${kind}` : ""].filter(Boolean).join("&");
    return call<ReconRunItem[]>("GET", `/reconciliations${q ? `?${q}` : ""}`);
  },
  reconRun: (id: number) => call<ReconRun>("GET", `/reconciliations/${id}`),
  reconSample: (kind: "gst" | "vat") => call<ReconRun>("POST", "/reconciliations/sample", { kind }),
  reconStartGst: (a: ReconStartGst) => {
    const f = new FormData();
    f.append("gstr2b_file", a.gstr2b);
    if (a.books) f.append("books_file", a.books);
    f.append("books_source", a.booksSource);
    if (a.companyId) f.append("company_id", String(a.companyId));
    if (a.clientLabel) f.append("client_label", a.clientLabel);
    if (a.booksFrom) f.append("books_from", a.booksFrom);
    if (a.booksTo) f.append("books_to", a.booksTo);
    if (a.tolerance) f.append("tolerance", a.tolerance);
    if (a.allowDuplicate) f.append("allow_duplicate", "true");
    return call<ReconRun>("POST", "/reconciliations/gst", undefined, f);
  },
  reconStartVat: (a: ReconStartVat) => {
    const f = new FormData();
    f.append("period_start", a.periodStart);
    f.append("period_end", a.periodEnd);
    f.append("ledger_source", a.ledgerSource);
    if (a.boxes) f.append("boxes", JSON.stringify(a.boxes));
    if (a.boxesFile) f.append("boxes_file", a.boxesFile);
    if (a.gl) f.append("gl_file", a.gl);
    if (a.companyId) f.append("company_id", String(a.companyId));
    if (a.clientLabel) f.append("client_label", a.clientLabel);
    if (a.tolerance) f.append("tolerance", a.tolerance);
    if (a.allowDuplicate) f.append("allow_duplicate", "true");
    return call<ReconRun>("POST", "/reconciliations/vat", undefined, f);
  },
  reconItems: (id: number, bucket?: string, offset = 0, limit = 200) =>
    call<{ total: number; rows: ReconItem[] }>("GET", `/reconciliations/${id}/items?offset=${offset}&limit=${limit}${bucket ? `&bucket=${bucket}` : ""}`),
  reconDecide: (id: number, n: number, decision: "confirm" | "reject", note: string) =>
    call<ReconItem>("POST", `/reconciliations/${id}/items/${n}/decision`, { decision, note }),
  reconVatAccounts: (id: number) => call<{ selected: string[]; accounts: Array<{ key: string; name: string; code: string; cls: string }> }>("GET", `/reconciliations/${id}/vat-accounts`),
  reconSetVatAccounts: (id: number, accounts: string[]) => call<ReconRun>("PUT", `/reconciliations/${id}/vat-accounts`, { accounts }),
  reconExplain: (id: number, limit?: number) => call<{ started: boolean; limit: number }>("POST", `/reconciliations/${id}/explain`, { limit }),
  reconReportPath: (id: number) => `/reconciliations/${id}/report.xlsx`,
  reconValidation: (id: number) => call<JtValidation>("GET", `/reconciliations/${id}/validation`),
};

/** Tally's ledger groups (the backend accepts these only). */
export const TALLY_GROUPS = [
  "Bank Accounts", "Bank OD A/c", "Branch / Divisions", "Capital Account", "Cash-in-Hand", "Current Assets",
  "Current Liabilities", "Deposits (Asset)", "Direct Expenses", "Direct Incomes", "Duties & Taxes", "Fixed Assets",
  "Indirect Expenses", "Indirect Incomes", "Investments", "Loans & Advances (Asset)", "Loans (Liability)",
  "Misc. Expenses (ASSET)", "Provisions", "Purchase Accounts", "Reserves & Surplus", "Sales Accounts",
  "Secured Loans", "Stock-in-Hand", "Sundry Creditors", "Sundry Debtors", "Suspense A/c", "Unsecured Loans",
];

// Small pure helpers for the reconciliation screens (kept apart from React so they can be tested).
import type { ReconItem, ReconRun } from "./api";

export const GST_BUCKETS: Array<{ id: string; label: string; tone: string }> = [
  { id: "MATCHED", label: "Matched", tone: "green" },
  { id: "AMOUNT_DIFFERS", label: "Amount differs", tone: "amber" },
  { id: "IN_BOOKS_NOT_IN_2B", label: "In books, not in 2B", tone: "red" },
  { id: "IN_2B_NOT_IN_BOOKS", label: "In 2B, not in books", tone: "blue" },
  { id: "PROBABLE_MATCH", label: "Probable matches", tone: "indigo" },
  { id: "GSTIN_MISMATCH", label: "GSTIN mismatch", tone: "red" },
  { id: "DUPLICATE_IN_BOOKS", label: "Duplicates in books", tone: "amber" },
  { id: "DUPLICATE_IN_2B", label: "Duplicates in 2B", tone: "grey" },
];

export const FLAG_TEXT: Record<string, string> = {
  invalid_gstin: "Supplier GSTIN is not valid",
  itc_not_available_in_2b: "GSTR-2B says ITC is not available",
  reverse_charge: "Reverse charge",
  tax_type_vs_state: "Tax type doesn't fit the states",
  both_igst_and_cgst: "Both IGST and CGST/SGST",
  no_supplier_invoice_number: "No supplier invoice number in the books",
  outside_return_period: "Dated after the return period",
  date_differs: "Dates differ",
  rounding: "Rounding difference",
  same_pan: "Same PAN, different state",
  different_pan: "Different PAN",
  gstin_candidates: "Several GSTINs could fit",
  confirmed_by_user: "Confirmed by a person",
  differs: "Differs",
  informational: "Informational",
};

export const BOX_STATUS: Record<string, { tone: string; label: string }> = {
  ties: { tone: "green", label: "Ties" },
  differs: { tone: "red", label: "Differs" },
  informational: { tone: "amber", label: "Differs (informational)" },
  not_compared: { tone: "grey", label: "Not compared" },
};

export const flagText = (f: string) => FLAG_TEXT[f] ?? f.replace(/_/g, " ");

/** The books/2B pairs of a GST item that disagree, so the table can highlight them. */
export function differingHeads(item: Pick<ReconItem, "diffs">): Set<string> {
  return new Set(Object.keys(item.diffs ?? {}));
}

/** How an item's AI text is shown: only text that passed the code's checks appears. */
export function aiState(i: Pick<ReconItem, "ai_status" | "explanation" | "ai_problem">): { tone: string; label: string; text: string; note: string } {
  if (i.ai_status === "done") return { tone: "indigo", label: "AI explanation", text: i.explanation, note: "" };
  if (i.ai_status === "withheld") return { tone: "red", label: "AI text withheld", text: "", note: i.ai_problem };
  return { tone: "grey", label: "Pending", text: "", note: "" };
}

export function explainLabel(run: Pick<ReconRun, "explain">): string {
  const e = run.explain;
  if (e.status === "running") return `Explaining… ${e.progress.attempted ?? 0} done`;
  if (e.status === "done") return "Explain what's left";
  return "Explain with AI";
}

export function modelWentDown(run: Pick<ReconRun, "explain">): boolean {
  return run.explain.status === "model_down";
}

/** Money text for a tax figure: blank for none, signed for a difference. */
export function signed(v: string | null | undefined): string {
  if (v == null || v === "") return "";
  return Number(v) > 0 ? `+${v}` : v;
}

export function itcAtRiskTone(v: string | undefined): string {
  return v && Number(v) > 0 ? "red" : "green";
}

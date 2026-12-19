// Small pure helpers for the audit-mode screens (kept apart from React so they can be tested).
import type { JtCompletenessStatus, JtException, JtRun, JtTest } from "./api";

export const CLASSES = ["cash", "receivable", "payable", "revenue", "expense", "asset", "liability", "equity", "tax", "suspense", "other"];
export const WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];

export const COMPLETENESS: Record<JtCompletenessStatus, { tone: string; label: string }> = {
  complete: { tone: "green", label: "Complete" },
  not_complete: { tone: "red", label: "Not shown complete" },
  not_checked: { tone: "amber", label: "Not checked" },
};

export function testStatus(t: Pick<JtTest, "status" | "reason">): { tone: string; label: string } {
  switch (t.status) {
    case "run": return { tone: "green", label: "Run" };
    case "not_applicable": return { tone: "grey", label: t.reason ? `Not applicable: ${t.reason}` : "Not applicable" };
    case "needs_parameter": return { tone: "amber", label: t.reason ? `Needs a parameter: ${t.reason}` : "Needs a parameter" };
    default: return { tone: "grey", label: "Not run" };
  }
}

/** How a finding's explanation is shown: the text only appears when it passed the code's checks. */
export function explanationState(e: JtException["explanation"]): { tone: string; label: string; text: string; note: string } {
  if (e.source === "code") return { tone: "grey", label: "Explained by code", text: e.reason, note: "" };
  if (e.stale) return { tone: "amber", label: "Stale (tests changed)", text: "", note: "" };
  if (e.status === "done") return { tone: "indigo", label: "AI explanation", text: e.reason, note: e.evidence };
  if (e.status === "withheld") return { tone: "red", label: "AI text withheld", text: "", note: e.problem };
  return { tone: "grey", label: "Pending", text: "", note: "" };
}

/** A fact value as plain text (never HTML). */
export function factText(v: unknown): string {
  if (v == null) return "";
  if (Array.isArray(v)) return v.map(factText).join(", ");
  if (typeof v === "object") return Object.entries(v as Record<string, unknown>).map(([k, x]) => `${k}: ${factText(x)}`).join("; ");
  return String(v);
}

export function factsLine(facts: Record<string, unknown>): string {
  return Object.entries(facts).map(([k, v]) => `${k.replace(/_/g, " ")}: ${factText(v)}`).join("; ");
}

export function explainButton(run: Pick<JtRun, "explain" | "status">, modelUp: boolean | undefined): { disabled: boolean; label: string; title: string } {
  const x = run.explain;
  if (run.status !== "tested") return { disabled: true, label: "Explain exceptions with AI", title: "Run the tests first" };
  if (x.status === "running") return { disabled: true, label: `Explaining… ${x.attempted ?? 0} so far`, title: "The AI is working through the exceptions" };
  if (modelUp === false || x.status === "model_down") {
    return { disabled: true, label: "Explain exceptions with AI", title: "The AI model isn't reachable. Results and the working paper are complete without explanations." };
  }
  const left = x.pending;
  return { disabled: left === 0, label: x.done + x.withheld > 0 ? "Explain more" : "Explain exceptions with AI",
    title: left === 0 ? "Every flagged entry has an explanation" : `${left} flagged entries still have no explanation` };
}

export function modelDown(run: Pick<JtRun, "explain">, modelUp: boolean | undefined): boolean {
  return run.explain.status === "model_down" || modelUp === false;
}

export function runStep(run: Pick<JtRun, "status" | "completeness" | "tested_at">): 1 | 2 | 3 | 4 {
  if (run.status === "loading" || run.status === "failed") return 1;
  if (run.status === "loaded") return run.completeness.status === "complete" ? 3 : 2;
  return 4;
}

export function period(start: string, end: string): string { return `${start} to ${end}`; }

export function sourceLabel(source: string): string {
  return ({ file: "Files", sample: "Sample", tally: "TallyPrime", quickbooks: "QuickBooks" } as Record<string, string>)[source] ?? source;
}

export function progressPercent(p: { done: number; total: number }): number {
  return p.total > 0 ? Math.min(100, Math.round((p.done / p.total) * 100)) : 0;
}

export function holidayLines(text: string): { dates: string[]; bad: string[] } {
  const lines = text.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
  const dates: string[] = [], bad: string[] = [];
  for (const l of lines) (/^\d{4}-\d{2}-\d{2}$/.test(l) && !Number.isNaN(Date.parse(l)) ? dates : bad).push(l);
  return { dates: Array.from(new Set(dates)).sort(), bad };
}

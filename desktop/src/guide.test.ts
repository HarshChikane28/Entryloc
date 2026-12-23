import { describe, expect, it } from "vitest";
import type { Batch } from "./api";
import { guide } from "./screens/Review";

const line = (line_no: number, ledger: string | null) => ({ line_no, ledger, needs_review: false, reviewed_by: "Jane Smith", new_ledger: null });
const batch = (over: Partial<Batch>): Batch => ({
  id: 1, company_id: 1, status: "proposed", bank_ledger: "HDFC Bank", source_file: "oct.csv", created_at: "2026-12-22T08:00:00+00:00",
  approved_by: null, approved_at: null, shadow_result: null, live_result: null, checks: [], new_ledgers: [],
  lines: [line(1, "Cash"), line(2, "Rent")], summary: {} as Batch["summary"], ...over,
} as unknown as Batch);
const g = (b: Batch, toReview = 0, qb = false) => guide(b, toReview, qb, "CA_AI_Test", "CA AI LAB", "Jane Smith");

describe("review sheet guide", () => {
  it("asks for the review while lines are open", () => {
    const r = g(batch({}), 3);
    expect([r.step, r.state, r.title]).toEqual([0, "now", "Review 3 lines"]);
  });
  it("puts new ledgers waiting for approval before the copy", () => {
    const r = g(batch({ new_ledgers: [{ id: 1, name: "Rent", status: "proposed" }] as Batch["new_ledgers"] }));
    expect([r.step, r.title]).toEqual([0, "Approve 1 new ledger"]);
  });
  it("moves on to step 2 once every line is decided, though the status is still proposed", () => {
    const r = g(batch({}));
    expect([r.step, r.state]).toEqual([1, "now"]);
    expect(r.title).toContain("CA_AI_Test");
  });
  it("names the line booked to a ledger the copy doesn't have", () => {
    const b = batch({ lines: [line(1, "Cash"), line(16, "Petrol")] as Batch["lines"],
      shadow_result: { ok: false, created: 14, altered: 0, errors: 0, verified: false, line_errors: ["Ledger 'Petrol' does not exist!"] } as Batch["shadow_result"] });
    const r = g(b);
    expect([r.step, r.state]).toEqual([1, "fail"]);
    expect(r.title).toContain("Petrol");
    expect(r.detail).toContain("Line 16");
    expect(r.actions).toEqual([{ label: "Show line 16", kind: "line", line: 16 }]);
  });
  it("asks to write again once no line uses the missing ledger", () => {
    const b = batch({ shadow_result: { ok: false, created: 0, altered: 0, errors: 1, line_errors: ["Ledger 'Petrol' does not exist!"] } as Batch["shadow_result"] });
    expect(g(b).title).toBe("Tally refused something in the copy");
  });
  it("blocks on errors before anything is written", () => {
    const r = g(batch({ checks: [{ code: "import", severity: "error", message: "x", line_no: null }] }));
    expect([r.step, r.state]).toEqual([0, "fail"]);
  });
  it("follows the later steps", () => {
    expect(g(batch({ status: "shadow_posted" })).step).toBe(2);
    expect(g(batch({ status: "approved", approved_by: "Jane Smith" })).title).toBe("Post to the real books (CA AI LAB)");
    expect(g(batch({ status: "post_failed" })).state).toBe("fail");
    expect(g(batch({ status: "posted" })).state).toBe("done");
    expect(g(batch({}), 0, true).title).toBe("Check the entries with QuickBooks");
  });
});

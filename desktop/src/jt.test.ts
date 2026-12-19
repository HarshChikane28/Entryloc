import { describe, expect, it } from "vitest";
import { explainButton, explanationState, factText, factsLine, holidayLines, progressPercent, runStep, testStatus } from "./jt";
import type { JtRun } from "./api";

const run = (over: Partial<JtRun> = {}): JtRun => ({
  status: "tested", completeness: { status: "complete" }, tested_at: "x",
  explain: { status: "idle", done: 0, withheld: 0, pending: 5, stale: 0 }, ...over,
} as unknown as JtRun);

describe("testStatus", () => {
  it("names the reason a test could not run", () => {
    expect(testStatus({ status: "run", reason: "" }).label).toBe("Run");
    expect(testStatus({ status: "not_applicable", reason: "no entry dates" }).label).toBe("Not applicable: no entry dates");
    expect(testStatus({ status: "needs_parameter", reason: "" }).tone).toBe("amber");
    expect(testStatus({ status: "not_run", reason: "" }).label).toBe("Not run");
  });
});

describe("explanationState", () => {
  const base = { status: "pending" as const, reason: "", evidence: "", problem: "", stale: false };
  it("shows text only when it passed the checks", () => {
    expect(explanationState({ ...base, status: "done", reason: "Weekend.", evidence: "Ask." })).toMatchObject({ label: "AI explanation", text: "Weekend." });
    expect(explanationState({ ...base, status: "withheld", reason: "leak", problem: "it gave a verdict" })).toMatchObject({ text: "", note: "it gave a verdict" });
    expect(explanationState({ ...base, status: "done", reason: "old", stale: true }).text).toBe("");
    expect(explanationState(base).label).toBe("Pending");
    expect(explanationState({ ...base, status: "done", reason: "Gap.", source: "code" }).label).toBe("Explained by code");
  });
});

describe("facts as text", () => {
  it("renders nested values as plain text", () => {
    expect(factText(["a", 1])).toBe("a, 1");
    expect(factText({ a: 1, b: [2, 3] })).toBe("a: 1; b: 2, 3");
    expect(factText(null)).toBe("");
    expect(factsLine({ basis_date: "2025-12-25", round_unit: 1000 })).toBe("basis date: 2025-12-25; round unit: 1000");
    expect(factText("<script>alert(1)</script>")).toBe("<script>alert(1)</script>"); // text stays text: React escapes it
  });
});

describe("explainButton", () => {
  it("is disabled before tests, while running, when the model is down and when nothing is left", () => {
    expect(explainButton(run({ status: "loaded" }), true).disabled).toBe(true);
    expect(explainButton(run({ explain: { status: "running", done: 0, withheld: 0, pending: 3, stale: 0, attempted: 2 } }), true).label).toContain("2 so far");
    expect(explainButton(run(), false)).toMatchObject({ disabled: true });
    expect(explainButton(run(), false).title).toContain("complete without explanations");
    expect(explainButton(run({ explain: { status: "done", done: 5, withheld: 0, pending: 0, stale: 0 } }), true).disabled).toBe(true);
    expect(explainButton(run(), true)).toMatchObject({ disabled: false, label: "Explain exceptions with AI" });
    expect(explainButton(run({ explain: { status: "done", done: 2, withheld: 0, pending: 3, stale: 0 } }), true).label).toBe("Explain more");
  });
});

describe("runStep and progress", () => {
  it("places a run on the stepper", () => {
    expect(runStep(run({ status: "loading" }))).toBe(1);
    expect(runStep(run({ status: "loaded", completeness: { status: "not_complete" } as never }))).toBe(2);
    expect(runStep(run({ status: "loaded" }))).toBe(3);
    expect(runStep(run())).toBe(4);
  });
  it("progress never passes 100 and handles an unknown total", () => {
    expect(progressPercent({ done: 3, total: 12 })).toBe(25);
    expect(progressPercent({ done: 20, total: 12 })).toBe(100);
    expect(progressPercent({ done: 0, total: 0 })).toBe(0);
  });
});

describe("holidayLines", () => {
  it("keeps real ISO dates once, sorted, and reports the rest", () => {
    expect(holidayLines("2025-12-26\n2025-12-25\n\n2025-12-25\n25/12/2025\n2025-13-40")).toEqual({
      dates: ["2025-12-25", "2025-12-26"], bad: ["25/12/2025", "2025-13-40"] });
  });
});

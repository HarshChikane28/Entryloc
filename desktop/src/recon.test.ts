import { describe, expect, it } from "vitest";
import { aiState, differingHeads, explainLabel, flagText, itcAtRiskTone, modelWentDown, signed, GST_BUCKETS } from "./recon";

describe("recon helpers", () => {
  it("lists the eight groups in the order the report uses", () => {
    expect(GST_BUCKETS.map((b) => b.id)).toEqual(["MATCHED", "AMOUNT_DIFFERS", "IN_BOOKS_NOT_IN_2B", "IN_2B_NOT_IN_BOOKS", "PROBABLE_MATCH", "GSTIN_MISMATCH", "DUPLICATE_IN_BOOKS", "DUPLICATE_IN_2B"]);
  });
  it("turns flags into words and never shows a raw code twice", () => {
    expect(flagText("itc_not_available_in_2b")).toBe("GSTR-2B says ITC is not available");
    expect(flagText("something_new")).toBe("something new");
  });
  it("highlights only the heads that differ", () => {
    expect([...differingHeads({ diffs: { igst: "900.00" } })]).toEqual(["igst"]);
    expect(differingHeads({ diffs: {} }).size).toBe(0);
  });
  it("shows AI text only when it passed the checks", () => {
    expect(aiState({ ai_status: "done", explanation: "x", ai_problem: "" }).text).toBe("x");
    const w = aiState({ ai_status: "withheld", explanation: "unsafe", ai_problem: "it gave a verdict" });
    expect(w.text).toBe("");
    expect(w.note).toBe("it gave a verdict");
    expect(aiState({ ai_status: "pending", explanation: "", ai_problem: "" }).label).toBe("Pending");
  });
  it("labels the explain button by state", () => {
    const run = (status: string, attempted = 0) => ({ explain: { status, progress: { attempted }, model_configured: true } });
    expect(explainLabel(run("idle"))).toBe("Explain with AI");
    expect(explainLabel(run("running", 3))).toBe("Explaining… 3 done");
    expect(explainLabel(run("done"))).toBe("Explain what's left");
    expect(modelWentDown(run("model_down"))).toBe(true);
  });
  it("signs differences and colours the ITC at risk", () => {
    expect(signed("60.00")).toBe("+60.00");
    expect(signed("-60.00")).toBe("-60.00");
    expect(signed(null)).toBe("");
    expect(itcAtRiskTone("9360.00")).toBe("red");
    expect(itcAtRiskTone("0.00")).toBe("green");
  });
});

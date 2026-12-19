import { describe, expect, it } from "vitest";
import { filenameFromDisposition } from "./disposition";

describe("filenameFromDisposition", () => {
  it("prefers the UTF-8 name, so non-Latin client names survive", () => {
    const h = `attachment; filename="entryloc-journal-testing-client-2026-run3.xlsx"; filename*=UTF-8''entryloc-%E6%A0%AA%E5%BC%8F%E4%BC%9A%E7%A4%BE-run3.xlsx`;
    expect(filenameFromDisposition(h, "x.xlsx")).toBe("entryloc-株式会社-run3.xlsx");
  });
  it("uses the plain name when there is no UTF-8 one", () => {
    expect(filenameFromDisposition('attachment; filename="a-b.xlsx"', "x.xlsx")).toBe("a-b.xlsx");
  });
  it("falls back when the header is missing or has no name", () => {
    expect(filenameFromDisposition(null, "x.xlsx")).toBe("x.xlsx");
    expect(filenameFromDisposition("attachment", "x.xlsx")).toBe("x.xlsx");
  });
  it("never lets a path through", () => {
    expect(filenameFromDisposition(`attachment; filename*=UTF-8''..%2F..%2Fevil.xlsx`, "x")).toBe(".._.._evil.xlsx");
  });
});

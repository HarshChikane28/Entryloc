import { describe, expect, it } from "vitest";
import { formatINR, isZero } from "./money";

describe("formatINR", () => {
  it("groups the Indian way and keeps paise exact", () => {
    expect(formatINR("123456.00")).toBe("₹1,23,456.00");
    expect(formatINR("12345678.5")).toBe("₹1,23,45,678.50");
    expect(formatINR("999.99")).toBe("₹999.99");
    expect(formatINR("1000")).toBe("₹1,000.00");
    expect(formatINR("100000")).toBe("₹1,00,000.00");
  });
  it("never rounds through a float", () => {
    expect(formatINR("90071992547409.99")).toBe("₹9,00,71,99,25,47,409.99");
    expect(formatINR("0.1")).toBe("₹0.10");
  });
  it("handles signs, zero and bad input", () => {
    expect(formatINR("-4320.00")).toBe("−₹4,320.00");
    expect(formatINR("-0.00")).toBe("₹0.00");
    expect(formatINR("abc")).toBe("");
    expect(formatINR(null)).toBe("");
    expect(formatINR("4320.00", false)).toBe("4,320.00");
  });
  it("isZero", () => {
    expect(isZero("0.00")).toBe(true);
    expect(isZero("12.00")).toBe(false);
  });
});

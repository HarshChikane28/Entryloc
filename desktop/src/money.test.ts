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

import { formatMoney } from "./money";

describe("formatMoney", () => {
  it("groups in thousands for pounds and keeps pence exact", () => {
    expect(formatMoney("1234.5", "GBP")).toBe("£1,234.50");
    expect(formatMoney("5665909.25", "GBP")).toBe("£5,665,909.25");
    expect(formatMoney("90071992547409.99", "GBP")).toBe("£90,071,992,547,409.99");
  });
  it("handles signs, zero, bad input and other currencies", () => {
    expect(formatMoney("-2405.55", "GBP")).toBe("−£2,405.55");
    expect(formatMoney("-0.00", "GBP")).toBe("£0.00");
    expect(formatMoney("x", "GBP")).toBe("");
    expect(formatMoney(null)).toBe("");
    expect(formatMoney("1000", "USD")).toBe("$1,000.00");
    expect(formatMoney("1000", "CHF")).toBe("CHF 1,000.00");
    expect(formatMoney("1234567", "INR")).toBe("₹12,34,567.00");
    expect(formatMoney("1234.5", "GBP", false)).toBe("1,234.50");
  });
});

describe("formatMoney with no currency", () => {
  it("shows plain numbers, with no symbol or stray space", () => {
    expect(formatMoney("1234.5", "")).toBe("1,234.50");
    expect(formatMoney("-0.5", "")).toBe("−0.50");
  });
});

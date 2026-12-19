import { describe, expect, it } from "vitest";
import { validTolerance } from "./tolerance";

describe("validTolerance", () => {
  it.each(["0", "1", "1.00", ".5", "1.", "10", "10.00", "0.005", " 2 "])("accepts %j", (t) => expect(validTolerance(t)).toBe(true));
  it.each(["", ".", "-1", "11", "10.01", "abc", "1e1", "NaN", "Infinity", "1,5", "--1", "٣", "100"])("rejects %j", (t) => expect(validTolerance(t)).toBe(false));
});

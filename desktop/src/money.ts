// Money comes from the backend as a string with two decimals ("123456.00"). It is never turned into a float:
// formatting works on the digits, so ₹ amounts stay exact.

/** "123456.5" → "₹1,23,456.50"; "-1000" → "−₹1,000.00". Empty or invalid input → "". */
export function formatINR(value: string | null | undefined, withSymbol = true): string {
  if (value == null) return "";
  const m = /^\s*(-)?(\d+)(?:\.(\d+))?\s*$/.exec(String(value));
  if (!m) return "";
  const [, minus, whole, frac = ""] = m;
  const paise = (frac + "00").slice(0, 2);
  const digits = whole.replace(/^0+(?=\d)/, "");
  let grouped = digits;
  if (digits.length > 3) {
    const last3 = digits.slice(-3);
    const rest = digits.slice(0, -3).replace(/\B(?=(\d{2})+(?!\d))/g, ",");
    grouped = `${rest},${last3}`;
  }
  const isZero = /^0*$/.test(digits) && /^0*$/.test(paise);
  return `${minus && !isZero ? "−" : ""}${withSymbol ? "₹" : ""}${grouped}.${paise}`;
}

/** True when the amount string is exactly zero. */
export function isZero(value: string | null | undefined): boolean {
  return value != null && /^\s*-?0*(\.0*)?\s*$/.test(value);
}

const SYMBOLS: Record<string, string> = { GBP: "£", USD: "$", EUR: "€", INR: "₹" };

/** An exact amount string in the client's currency: "1234.5" + GBP → "£1,234.50". INR keeps lakh/crore grouping. */
export function formatMoney(value: string | null | undefined, currency = "GBP", withSymbol = true): string {
  if (currency === "INR") return formatINR(value, withSymbol);
  if (value == null) return "";
  const m = /^\s*(-)?(\d+)(?:\.(\d+))?\s*$/.exec(String(value));
  if (!m) return "";
  const [, minus, whole, frac = ""] = m;
  const cents = (frac + "00").slice(0, 2);
  const digits = whole.replace(/^0+(?=\d)/, "");
  const grouped = digits.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  const isZero = /^0*$/.test(digits) && /^0*$/.test(cents);
  return `${minus && !isZero ? "−" : ""}${withSymbol && currency ? (SYMBOLS[currency] ?? `${currency} `) : ""}${grouped}.${cents}`;
}

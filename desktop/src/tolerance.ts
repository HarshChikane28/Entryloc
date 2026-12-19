/** The server's tolerance rule, checked early: a plain number from 0 to 10. ".5" and "1." are fine, as they are on the server. */
export const validTolerance = (t: string): boolean => {
  const s = t.trim();
  return /^(\d{1,2}(\.\d*)?|\.\d+)$/.test(s) && Number(s) <= 10;
};

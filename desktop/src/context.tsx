import { createContext, useContext } from "react";
import type { Company, Health, Software, User } from "./api";

export const BOOKS: Record<Software, string> = { tally: "TallyPrime", quickbooks: "QuickBooks" };

export type Screen =
  | { name: "statements" }
  | { name: "review"; batchId: number }
  | { name: "clients" }
  | { name: "activity" }
  | { name: "model" }
  | { name: "chat" }
  | { name: "audit" }
  | { name: "auditRun"; runId: number }
  | { name: "reconcile" }
  | { name: "reconRun"; runId: number };

export type AppState = {
  /** The signed-in user's name: every review and approval is recorded under it. */
  reviewer: string;
  user: User;
  /** The books this session works on: the main page shows that software's clients only. */
  software: Software;
  company: Company | null;
  companies: Company[];
  health: Health | null;
  go: (s: Screen) => void;
  toast: (text: string) => void;
  reloadCompanies: () => Promise<void>;
  selectCompany: (id: number) => void;
};

export const App = createContext<AppState>(null as unknown as AppState);
export const useApp = () => useContext(App);

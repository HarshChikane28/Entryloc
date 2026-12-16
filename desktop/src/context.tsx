import { createContext, useContext } from "react";
import type { Company, Health } from "./api";

export type Screen =
  | { name: "statements" }
  | { name: "review"; batchId: number }
  | { name: "clients" }
  | { name: "activity" }
  | { name: "model" }
  | { name: "chat" };

export type AppState = {
  reviewer: string;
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

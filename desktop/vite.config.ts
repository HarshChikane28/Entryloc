import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The backend listens on 127.0.0.1:8765 only and allows localhost origins (CORS), so the app calls it directly.
export default defineConfig({
  plugins: [react()],
  server: { host: "127.0.0.1" },
  clearScreen: false,
});

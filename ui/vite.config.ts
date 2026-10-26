import { readFileSync } from "node:fs";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Dev only: the browser preview talks to ah-core through /core, and the dev server adds the API token from .env,
// so it never sits in a page URL or the browser. The Tauri app gets the token from the shell instead.
function apiToken(): string {
  try {
    return readFileSync("../.env", "utf8").match(/^AH_API_TOKEN=(.*)$/m)?.[1].trim() ?? "";
  } catch {
    return "";
  }
}

export default defineConfig({
  plugins: [react()],
  clearScreen: false,
  server: {
    port: 1420, strictPort: true, host: "127.0.0.1",
    proxy: {
      "/core": {
        target: "http://127.0.0.1:8766", rewrite: (p) => p.replace(/^\/core/, ""),
        headers: { Authorization: `Bearer ${apiToken()}` },
      },
    },
  },
});

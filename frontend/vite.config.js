import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Dev server runs on port 5173 by default.
// Proxies /api requests to the Flask backend (port 5000) so the
// frontend can call relative paths in both dev and prod.
export default defineConfig({
  plugins: [react()],
  server: {
    host: true,
    port: 5173,
    allowedHosts: ["ripperdev"],
    proxy: {
      "/api": {
        target: "http://localhost:5000",
        changeOrigin: true,
      },
    },
  },
});

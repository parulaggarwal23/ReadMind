import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// In dev, /api is proxied to the FastAPI backend so no CORS setup is needed.
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: { "/api": { target: process.env.VITE_BACKEND || "http://localhost:8000", changeOrigin: true } },
  },
  // `vite preview` serves the production build; the e2e tests run against it
  preview: {
    port: 4173,
    proxy: { "/api": { target: process.env.VITE_BACKEND || "http://localhost:8000", changeOrigin: true } },
  },
});

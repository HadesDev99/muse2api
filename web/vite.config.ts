import path from "path"
import tailwindcss from "@tailwindcss/vite"
import react from "@vitejs/plugin-react"
import { defineConfig } from "vite"
import { viteSingleFile } from "vite-plugin-singlefile"

export default defineConfig({
  plugins: [react(), tailwindcss(), viteSingleFile()],
  resolve: {
    alias: {
      "@": path.resolve(__dirname, "./src"),
      "@skills": path.resolve(__dirname, "../skills"),
    },
  },
  build: {
    outDir: "dist",
    emptyOutDir: true,
    cssCodeSplit: false,
    assetsInlineLimit: 100000000,
  },
  server: {
    proxy: {
      "/admin": {
        target: "http://127.0.0.1:18610",
        ws: true,
      },
      "/v1": "http://127.0.0.1:18610",
      "/healthz": "http://127.0.0.1:18610",
      "/readyz": "http://127.0.0.1:18610",
    },
  },
})

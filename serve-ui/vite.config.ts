import { defineConfig } from "vite";
import react from "@vitejs/plugin-react-swc";
import path from "node:path";

export default defineConfig({
  plugins: [react()],
  build: {
    outDir: path.resolve(__dirname, "../brain/serve/static"),
    emptyOutDir: true,
  },
  test: {
    environment: "jsdom",
    globals: true,
  },
});

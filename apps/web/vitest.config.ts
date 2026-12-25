import path from "node:path";
import { fileURLToPath } from "node:url";

import { defineConfig } from "vitest/config";

const rootDir = path.dirname(fileURLToPath(import.meta.url));

export default defineConfig({
  // Same JSX runtime as Next, so component modules can be rendered in tests (react-dom/server).
  // Vite 8 transforms with Oxc (the `esbuild` option is ignored); without this
  // it follows tsconfig's `jsx: "preserve"` (Next's) and leaves JSX untransformed.
  oxc: { jsx: { runtime: "automatic" } },
  resolve: {
    alias: {
      "@": rootDir,
    },
  },
  test: {
    environment: "node",
    // *.test.tsx: hook and component tests that opt into a DOM per file (`@vitest-environment happy-dom`).
    include: ["**/*.test.ts", "**/*.test.tsx"],
    exclude: ["node_modules/**", ".next/**"],
  },
});

import { fileURLToPath } from "url";
import { defineConfig } from "vitest/config";

export default defineConfig({
  // The same "@/" root as tsconfig.json's paths, so route modules load under test.
  resolve: { alias: { "@": fileURLToPath(new URL(".", import.meta.url)) } },
  test: {
    environment: "node",
  },
});

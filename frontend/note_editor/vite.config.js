import { defineConfig } from "vite";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";

const projectDirectory = fileURLToPath(new URL(".", import.meta.url));

export default defineConfig({
  base: "./",
  build: {
    outDir: resolve(projectDirectory, "../../resources/note_editor"),
    emptyOutDir: true,
    rollupOptions: {
      input: resolve(projectDirectory, "index.html"),
    },
  },
});

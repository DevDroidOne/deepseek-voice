import { build } from "esbuild";
import { copyFileSync, cpSync, mkdirSync, rmSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const dist = join(here, "dist");
mkdirSync(dist, { recursive: true });
rmSync(join(dist, "assets"), { recursive: true, force: true });

await build({
  absWorkingDir: here,
  entryPoints: ["src/main.jsx"],
  bundle: true,
  outfile: "dist/bundle.js",
  assetNames: "assets/[name]-[hash]",
  publicPath: "./",
  loader: {
    ".woff": "file",
    ".woff2": "file",
    ".ttf": "file",
    ".otf": "file",
    ".svg": "file",
    ".png": "file",
    ".jpg": "file",
    ".jpeg": "file",
    ".gif": "file",
    ".webp": "file",
  },
  define: {
    "process.env.NODE_ENV": '"production"',
  },
  conditions: ["production"],
  jsx: "automatic",
  minify: true,
  sourcemap: false,
  logLevel: "info",
});

copyFileSync(join(here, "src/index.html"), join(dist, "index.html"));
// Excalidraw loads canvas fonts at runtime from EXCALIDRAW_ASSET_PATH/fonts/
// (otherwise it falls back to esm.sh). Keep them local so the board is offline-friendly.
cpSync(
  join(here, "node_modules/@excalidraw/excalidraw/dist/prod/fonts"),
  join(dist, "fonts"),
  { recursive: true, force: true }
);
console.log("Study Board built ->", dist);

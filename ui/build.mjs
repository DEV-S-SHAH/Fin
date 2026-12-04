// Compiles ui/src/<surface>/*.ts to ui/fingraph/<surface>/*.js, one file per file.
// No bundling: pages load these as native ES modules and server.py serves them
// from explicit filename allow-lists, so output names must match the .ts names.
import { transform } from "esbuild";
import { readdir, readFile, writeFile, mkdir, watch } from "node:fs/promises";
import { dirname, join, relative } from "node:path";
import { fileURLToPath } from "node:url";

const root = dirname(fileURLToPath(import.meta.url));
const SRC = join(root, "src");
const OUT = join(root, "fingraph");

async function* walk(dir) {
  for (const e of await readdir(dir, { withFileTypes: true })) {
    const p = join(dir, e.name);
    if (e.isDirectory()) yield* walk(p);
    else if (e.name.endsWith(".ts") && !e.name.endsWith(".d.ts")) yield p;
  }
}

async function compile(file) {
  const rel = relative(SRC, file).replace(/\.ts$/, ".js");
  const src = await readFile(file, "utf8");
  const { code } = await transform(src, {
    loader: "ts", format: "esm", target: "es2022", sourcefile: relative(root, file),
  });
  const dest = join(OUT, rel);
  await mkdir(dirname(dest), { recursive: true });
  await writeFile(dest, `// GENERATED from ui/src/${relative(SRC, file)} - edit the .ts, then run \`npm run build\` in ui/.\n${code}`);
  return rel;
}

let n = 0;
for await (const f of walk(SRC)) { await compile(f); n++; }
console.log(`built ${n} files`);

if (process.argv.includes("--watch")) {
  for await (const ev of watch(SRC, { recursive: true })) {
    if (ev.filename?.endsWith(".ts")) {
      try { console.log("rebuilt", await compile(join(SRC, ev.filename))); } catch (e) { console.error(e.message); }
    }
  }
}

#!/usr/bin/env node
// Build the single-file standalone: dist/control-panel.html, inlined from the sources.
// Zero dependencies. Inlines styles.css into a <style> and data.js/engine.js/ui.js into
// <script> blocks (preserving load order), producing a self-contained, offline HTML with no
// runtime unpacker. Run after editing any app/ source:  node build.mjs
import { createHash } from 'node:crypto';
import { readFileSync, writeFileSync, mkdirSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const read = (f) => readFileSync(join(HERE, f), 'utf8').replace(/\r\n/g, '\n');

// Inlined <script> content must not contain a literal </script> (or <!--) that would close the tag early.
const safeJs = (s) => s.replace(/<\/(script)/gi, '<\\/$1').replace(/<!--/g, '<\\!--');

let html = read('index.html');
const css = read('styles.css');

// 1) stylesheet link -> inline <style>
html = html.replace(/<link rel="stylesheet" href="styles\.css"\s*\/?>/,
  () => `<style>\n${css}\n</style>`);

// 2) drop the Claude-Design canvas thumbnail template (not needed in the standalone)
html = html.replace(/<template id="__bundler_thumbnail">[\s\S]*?<\/template>\s*/,'');

// 3) external scripts -> inline (preserve order: data -> engine -> ui) + SHA-256 CSP hashes
const scriptHashes = [];
for (const f of ['data.js', 'engine.js', 'ui.js']) {
  const tag = new RegExp(`<script src="${f.replace('.', '\\.')}"></script>`);
  if (!tag.test(html)) throw new Error(`source tag for ${f} not found in index.html`);
  const body = `\n${safeJs(read(f))}\n`;
  const digest = createHash('sha256').update(body, 'utf8').digest('base64');
  scriptHashes.push(`'sha256-${digest}'`);
  html = html.replace(tag, () => `<script>${body}</script>`);
}

// 4) lock standalone Content-Security-Policy script-src to exact inlined script hashes
if (!html.includes("script-src 'self'")) {
  throw new Error("CSP script-src 'self' directive not found in index.html");
}
html = html.replace("script-src 'self'", () => `script-src ${scriptHashes.join(' ')}`);

const out = join(HERE, 'dist', 'control-panel.html');
mkdirSync(dirname(out), { recursive: true });
writeFileSync(out, html);
console.log(`built ${out}  (${(html.length / 1024).toFixed(1)} KB, fully inlined, offline)`);

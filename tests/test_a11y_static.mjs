import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const read = (...parts) => fs.readFileSync(path.join(ROOT, ...parts), "utf8");

function linearize(channel) {
  const c = channel / 255;
  return c <= 0.04045 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
}

function luminance(hex) {
  const clean = hex.replace("#", "");
  assert.match(clean, /^[0-9a-fA-F]{6}$/, `expected 6-digit hex color, got ${hex}`);
  const n = parseInt(clean, 16);
  const r = (n >> 16) & 255;
  const g = (n >> 8) & 255;
  const b = n & 255;
  return 0.2126 * linearize(r) + 0.7152 * linearize(g) + 0.0722 * linearize(b);
}

function contrastRatio(fg, bg) {
  const l1 = luminance(fg);
  const l2 = luminance(bg);
  return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
}

function extractCssVars(cssBlock) {
  const vars = {};
  for (const m of cssBlock.matchAll(/(--[a-z0-9-]+)\s*:\s*([^;]+);/gi)) {
    vars[m[1]] = m[2].trim();
  }
  return vars;
}

function extractBlock(css, marker) {
  const idx = css.indexOf(marker);
  assert.ok(idx >= 0, `CSS block marker not found: ${marker}`);
  const open = css.indexOf("{", idx);
  assert.ok(open >= 0, `Opening brace not found for: ${marker}`);
  let depth = 0;
  for (let i = open; i < css.length; i++) {
    if (css[i] === "{") depth++;
    else if (css[i] === "}") {
      depth--;
      if (depth === 0) return css.slice(open + 1, i);
    }
  }
  assert.fail(`Unclosed CSS block for: ${marker}`);
}

test("app/index.html landmarks, heading outline, and ARIA live regions", () => {
  const html = read("app", "index.html");
  assert.ok(html.includes('class="skip-link" href="#main"'));
  assert.ok(html.includes('<main class="main" id="main" tabindex="-1">'));
  assert.ok(html.includes("</main>"));
  assert.ok(html.includes('<h1 class="brand-name">'));
  assert.ok(html.includes('id="sr-status" class="sr-only" role="status" aria-live="polite" aria-atomic="true"'));
  const detailLine = html.split(/\r?\n/).find((l) => l.includes('id="detail"')) || "";
  assert.ok(!detailLine.includes("aria-live"));
  const roLine = html.split(/\r?\n/).find((l) => l.includes('id="readonly-banner"')) || "";
  assert.ok(!roLine.includes('role="status"'));
  const execLine = html.split(/\r?\n/).find((l) => l.includes('id="exec"')) || "";
  assert.ok(!execLine.includes("aria-label="));
  assert.ok(execLine.includes('aria-pressed="true"'));
});

test("app/engine.js decorates all 11 inline SVGs and uses live-tick patchers", () => {
  const js = read("app", "engine.js");
  const iconStart = js.indexOf("const ICON = {");
  const iconEnd = js.indexOf("};", iconStart);
  assert.ok(iconStart >= 0 && iconEnd > iconStart);
  const iconBlock = js.slice(iconStart, iconEnd);
  const svgs = iconBlock.match(/<svg\b[^>]*>/g) || [];
  assert.equal(svgs.length, 11, "expected 11 ICON SVGs");
  for (const tag of svgs) {
    assert.ok(tag.includes('aria-hidden="true"'), `SVG missing aria-hidden: ${tag}`);
    assert.ok(tag.includes('focusable="false"'), `SVG missing focusable="false": ${tag}`);
  }
  assert.ok(js.includes("patchStepProgress(recipe, inst)"));
  assert.ok(js.includes("patchTelemetry(recipe, inst)"));
});

test("app/ui.js enforces headings, native dialog, non-focusable card badges, and Escape tooltip dismissal", () => {
  const js = read("app", "ui.js");
  assert.ok(js.includes("trustBadges(r, false)"), "card() badges must be non-interactive");
  assert.ok(js.includes("trustBadges(r, true)"), "detail header badges should be interactive");
  assert.ok(js.includes('<h2 class="dh-title mt8">'));
  assert.ok(js.includes('<h2 class="modal-h" id="m-h">'));
  assert.ok(js.includes("<dialog "));
  assert.ok(js.includes('aria-modal="true"'));
  assert.ok(js.includes("showModal"));
  assert.ok(js.includes('data-act="back-to-catalog"'));
  assert.ok(js.includes("data-tip-dismissed"));
  assert.ok(js.includes("announceFilterCount"));
  assert.ok(js.includes('role="meter"'));
  assert.ok(js.includes('role="progressbar"'));
  assert.ok(js.includes("ex.setAttribute('aria-pressed'"));
});

test("app/styles.css meets WCAG 2.2 AA contrast, target sizes, 320px reflow, focus-within, and reduced motion", () => {
  const css = read("app", "styles.css");
  const darkVars = extractCssVars(extractBlock(css, ":root {"));
  const lightVars = extractCssVars(extractBlock(css, '[data-theme="light"] {'));

  // Dark theme ink-faint contrast >= 4.5:1 against panels & backgrounds
  for (const bgKey of ["--bg-0", "--bg-1", "--panel-solid"]) {
    const ratio = contrastRatio(darkVars["--ink-faint"], darkVars[bgKey]);
    assert.ok(ratio >= 4.5, `dark --ink-faint vs ${bgKey} = ${ratio.toFixed(2)}:1 (< 4.5:1)`);
  }
  assert.match(darkVars["--hair-strong"], /0\.54\)$/);

  // Light theme accent/semantic colors >= 4.5:1 on white panel-solid & bg-1
  for (const fgKey of ["--accent", "--cyan", "--warn", "--andon", "--modifier", "--ink-faint"]) {
    for (const bgKey of ["--panel-solid", "--bg-1"]) {
      const ratio = contrastRatio(lightVars[fgKey], lightVars[bgKey]);
      assert.ok(ratio >= 4.5, `light ${fgKey} vs ${bgKey} = ${ratio.toFixed(2)}:1 (< 4.5:1)`);
    }
  }
  assert.match(lightVars["--hair-strong"], /0\.50?\)$/);

  // Light primary/cyan/warn/danger buttons use white text
  assert.ok(css.includes('[data-theme="light"] .btn-cyan { color: #ffffff; }'));
  assert.ok(css.includes('[data-theme="light"] .btn-warn { color: #ffffff; }'));
  assert.ok(contrastRatio("#ffffff", lightVars["--cyan"]) >= 4.5);
  assert.ok(contrastRatio("#ffffff", lightVars["--warn"]) >= 4.5);

  // Card border uses --hair-strong
  const cardBlock = extractBlock(css, ".card {");
  assert.ok(cardBlock.includes("var(--hair-strong)"));

  // Focus-within on search bar
  assert.ok(css.includes(".search:focus-within"));

  // Skip-link & sr-only
  assert.ok(css.includes(".skip-link"));
  assert.ok(css.includes(".sr-only"));

  // Target sizes >= 24x24px
  const badgeBlock = extractBlock(css, ".badge {");
  assert.ok(badgeBlock.includes("min-height: 24px") && badgeBlock.includes("min-width: 24px"));
  const lockBlock = extractBlock(css, ".field .lock {");
  assert.ok(lockBlock.includes("min-height: 24px") && lockBlock.includes("min-width: 24px"));

  // Tooltip hover bridge & dismissal
  assert.ok(css.includes(".badge .tip::after"));
  assert.ok(css.includes("pointer-events: auto"));
  assert.ok(css.includes('data-tip-dismissed="true"'));

  // 320px reflow
  const topbarBlock = extractBlock(css, ".topbar {");
  assert.ok(topbarBlock.includes("flex-wrap: wrap"));
  const mobileBlock = extractBlock(css, "@media (max-width: 760px)");
  assert.ok(mobileBlock.includes("border-left: none"));
  assert.ok(mobileBlock.includes("grid-template-columns: 1fr"));
  assert.ok(mobileBlock.includes("overflow: visible"));
  assert.ok(mobileBlock.includes(".detail-back"));

  // Reduced motion
  const rmBlock = extractBlock(css, "@media (prefers-reduced-motion: reduce)");
  assert.ok(rmBlock.includes("animation-iteration-count: 1 !important"));
  assert.ok(rmBlock.includes("scroll-behavior: auto !important"));
});

test("app/dist/control-panel.html includes rebuilt accessibility features and no external refs", () => {
  const html = read("app", "dist", "control-panel.html");
  assert.ok(html.includes('class="skip-link" href="#main"'));
  assert.ok(html.includes('<main class="main" id="main" tabindex="-1">'));
  assert.ok(html.includes('<h1 class="brand-name">'));
  assert.ok(html.includes('id="sr-status"'));
  assert.ok(html.includes('role="meter"'));
  assert.ok(html.includes('role="progressbar"'));
  assert.ok(html.includes("<dialog "));
  assert.ok(html.includes("back-to-catalog"));
  assert.ok(!html.includes('href="styles.css"'));
  assert.ok(!html.includes('src="data.js"'));
  assert.ok(!html.includes('src="engine.js"'));
  assert.ok(!html.includes('src="ui.js"'));
});

test("site/ Starlight tokens, logo alt, theme version, and mobile menu dismissal", () => {
  const starlightCss = read("site", "src", "styles", "starlight-custom.css");
  assert.ok(!/^\s*:root\s*\{/m.test(starlightCss), "must not use unlayered bare :root {");
  const darkVars = extractCssVars(extractBlock(starlightCss, ":root:not([data-theme='light'])"));
  const lightVars = extractCssVars(extractBlock(starlightCss, ":root[data-theme='light']"));
  assert.ok(contrastRatio(darkVars["--sl-color-accent-high"], darkVars["--sl-color-accent-low"]) >= 4.5);
  assert.ok(contrastRatio(lightVars["--sl-color-accent-high"], lightVars["--sl-color-accent-low"]) >= 4.5);
  assert.ok(contrastRatio(lightVars["--sl-color-accent"], "#ffffff") >= 4.5);

  const astroConfig = read("site", "astro.config.mjs");
  assert.ok(astroConfig.includes("alt: ''"), "Starlight logo alt should be empty (decorative next to title)");

  const sitePkg = JSON.parse(read("site", "package.json"));
  const themeVer = sitePkg.dependencies["@mcptoolshop/site-theme"];
  assert.match(themeVer, /^\^2\.(4\.[1-9]|[5-9]\d*\.\d+)$/, `expected site-theme >=2.4.1, got ${themeVer}`);

  const indexAstro = read("site", "src", "pages", "index.astro");
  assert.ok(indexAstro.includes("header details[open]"));
  assert.ok(indexAstro.includes("Escape"));
  assert.ok(indexAstro.includes('a[href^="#"]'));
});

test("site/dist built HTML & CSS checks when built", (t) => {
  const distIndex = path.join(ROOT, "site", "dist", "index.html");
  if (!fs.existsSync(distIndex)) {
    t.skip("site/dist not built yet");
    return;
  }
  const indexHtml = fs.readFileSync(distIndex, "utf8");
  assert.ok(indexHtml.includes("header details[open]") || indexHtml.includes("Escape"), "built index should include mobile menu Escape handler");

  const handbookIndex = path.join(ROOT, "site", "dist", "handbook", "index.html");
  if (fs.existsSync(handbookIndex)) {
    const hbHtml = fs.readFileSync(handbookIndex, "utf8");
    const logoImg = (hbHtml.match(/<img\b[^>]*>/g) || []).find((img) => img.includes("logo"));
    if (logoImg) {
      assert.match(logoImg, /\balt(?:="")?(?=\s|>)/, `handbook logo img should have empty alt: ${logoImg}`);
      assert.doesNotMatch(logoImg, /\balt="[^"]+"/, `handbook logo img alt must be empty: ${logoImg}`);
    }
  }
  const astroDir = path.join(ROOT, "site", "dist", "_astro");
  if (fs.existsSync(astroDir)) {
    const cssText = fs
      .readdirSync(astroDir)
      .filter((f) => f.endsWith(".css"))
      .map((f) => fs.readFileSync(path.join(astroDir, f), "utf8"))
      .join("\n");
    assert.ok(cssText.includes(":root:not([data-theme=light])"), "built CSS should scope dark cyan accent");
    assert.ok(cssText.includes(":root[data-theme=light]"), "built CSS should define light cyan accent");
    assert.ok(cssText.includes("#0e7490") && cssText.includes("#164e63"), "built CSS should include light AA cyan tokens");
  }
});

test(".github dependabot and workflow hardening", () => {
  const dependabot = read(".github", "dependabot.yml");
  assert.ok(dependabot.includes('package-ecosystem: "uv"'));
  assert.ok(!dependabot.includes('package-ecosystem: "pip"'));
  assert.ok(dependabot.includes("applies-to: security-updates"));
  assert.ok(dependabot.includes("open-pull-requests-limit: 0"));

  const ci = read(".github", "workflows", "ci.yml");
  assert.ok(ci.includes("persist-credentials: false"));
  assert.ok(ci.includes('python-version: ["3.11", "3.12"]'));
  assert.ok(ci.includes("npm audit --audit-level=low"));
  assert.ok(ci.includes("tests/test_a11y_static.mjs"));

  const pages = read(".github", "workflows", "pages.yml");
  assert.ok(pages.includes("persist-credentials: false"));

  const release = read(".github", "workflows", "release.yml");
  assert.ok(release.includes("build:"));
  assert.ok(release.includes("publish-npm:"));
  assert.ok(release.includes("release:"));
  assert.ok(release.includes("upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9"));
  assert.ok(release.includes("download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333"));
  assert.ok(release.includes("persist-credentials: false"));
  // Verify every `uses:` is pinned by a 40-char SHA
  for (const m of release.matchAll(/uses:\s*([^\s#]+)/g)) {
    assert.match(m[1], /@[0-9a-f]{40}$/, `unpinned action in release.yml: ${m[1]}`);
  }
});

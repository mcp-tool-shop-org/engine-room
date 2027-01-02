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

test("app/index.html landmarks, heading outline, CSP, catalog-state, and ARIA live regions", () => {
  const html = read("app", "index.html");
  assert.ok(html.includes('class="skip-link" href="#main"'));
  assert.ok(html.includes('<main class="main" id="main" tabindex="-1">'));
  assert.ok(html.includes("</main>"));
  assert.ok(html.includes('<h1 class="brand-name">'));
  assert.ok(html.includes('id="sr-status" class="sr-only" role="status" aria-live="polite" aria-atomic="true"'));
  assert.ok(html.includes('http-equiv="Content-Security-Policy"'));
  assert.ok(html.includes('id="catalog-state"'), "catalog state container must be sibling outside listbox");
  assert.ok(!html.toLowerCase().includes("<script>"), "index.html must not contain inline scripts");
  const detailLine = html.split(/\r?\n/).find((l) => l.includes('id="detail"')) || "";
  assert.ok(!detailLine.includes("aria-live"));
  const roLine = html.split(/\r?\n/).find((l) => l.includes('id="readonly-banner"')) || "";
  assert.ok(!roLine.includes('role="status"'));
  const execLine = html.split(/\r?\n/).find((l) => l.includes('id="exec"')) || "";
  assert.ok(!execLine.includes("aria-label="));
  assert.ok(execLine.includes('aria-pressed="true"'));
  const themeLine = html.split(/\r?\n/).find((l) => l.includes('id="theme-toggle"')) || "";
  assert.ok(themeLine.includes('aria-pressed="false"'), "theme toggle must declare aria-pressed");
  assert.ok(themeLine.includes('aria-label="Switch to light theme"'), "theme toggle must declare dynamic initial label");
});

test("app/engine.js decorates all 11 inline SVGs, uses workflow/tick patchers, and removes dead code", () => {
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
  assert.ok(js.includes("patchWorkflow(recipe, inst)"));
  assert.ok(js.includes("openModal(modal)"));
  assert.ok(js.includes("_replayLedger("));
  assert.ok(!js.includes("function isSupportedKind"), "dead isSupportedKind helper must be removed");
});

test("app/ui.js enforces headings, native dialog, sibling lock button, catalog-state, and Escape tooltip dismissal", () => {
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
  assert.ok(js.includes('#catalog-state'));
  assert.ok(js.includes('<button type="button" class="lock has-tip"'));
  assert.ok(js.includes("openModal("));
  assert.ok(js.includes("patchWorkflow("));
  assert.ok(js.includes("syncConfigFieldAria("));
  assert.ok(js.includes('aria-invalid="true"'));
  assert.ok(js.includes('role="alert"'));
  assert.ok(js.includes('<th scope="col">Upstream</th>'));
  assert.ok(js.includes('tabindex="0" role="region"'));
  assert.ok(js.includes("Switch to dark theme") && js.includes("Switch to light theme"));
  assert.ok(!js.includes("toastSeq"), "dead toastSeq counter must be removed");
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
  const searchInputBlock = extractBlock(css, ".search input {");
  assert.ok(searchInputBlock.includes("min-height: 36px"), "#search input must meet >= 24px target size");

  // Form inputs preserve :focus-visible outline and forced-colors focus indicators
  const fieldInputBlock = extractBlock(css, ".field input, .field select {");
  assert.ok(!fieldInputBlock.includes("outline: none"), ".field input/select must not suppress focus outline");
  assert.ok(css.includes("@media (forced-colors: active)"), "must include forced-colors focus indicator rules");

  // Tooltip hover bridge & dismissal
  assert.ok(css.includes(".badge .tip::after"));
  assert.ok(css.includes("pointer-events: auto"));
  assert.ok(css.includes('data-tip-dismissed="true"'));

  // 320px reflow + modal reflow + detail tooltip containment
  const topbarBlock = extractBlock(css, ".topbar {");
  assert.ok(topbarBlock.includes("flex-wrap: wrap"));
  const modalActionsBlock = extractBlock(css, ".modal-actions {");
  assert.ok(modalActionsBlock.includes("flex-wrap: wrap"), "modal actions must wrap at 320px");
  assert.ok(css.includes(".dh-badges .badge .tip"), "detail tooltips must left-align to prevent clipping");
  const mobileBlock = extractBlock(css, "@media (max-width: 760px)");
  assert.ok(mobileBlock.includes("border-left: none"));
  assert.ok(mobileBlock.includes("grid-template-columns: 1fr"));
  assert.ok(mobileBlock.includes("overflow: visible"));
  assert.ok(mobileBlock.includes(".detail-back"));
  assert.ok(mobileBlock.includes(".modal-inner { padding: 16px; }"));

  // Reduced motion
  const rmBlock = extractBlock(css, "@media (prefers-reduced-motion: reduce)");
  assert.ok(rmBlock.includes("animation-iteration-count: 1 !important"));
  assert.ok(rmBlock.includes("scroll-behavior: auto !important"));
});

test("app/dist/control-panel.html includes rebuilt accessibility features, CSP, and no external refs", () => {
  const html = read("app", "dist", "control-panel.html");
  assert.ok(html.includes('class="skip-link" href="#main"'));
  assert.ok(html.includes('<main class="main" id="main" tabindex="-1">'));
  assert.ok(html.includes('<h1 class="brand-name">'));
  assert.ok(html.includes('id="sr-status"'));
  assert.ok(html.includes('id="catalog-state"'));
  assert.ok(html.includes('http-equiv="Content-Security-Policy"'));
  assert.ok(html.includes("'sha256-"));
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
  assert.ok(darkVars["--ec-focusBrd"], "starlight-custom.css must define dark --ec-focusBrd");
  assert.ok(lightVars["--ec-focusBrd"], "starlight-custom.css must define light --ec-focusBrd");
  assert.ok(contrastRatio(darkVars["--ec-focusBrd"], "#011627") >= 3.0);
  assert.ok(contrastRatio(darkVars["--ec-focusBrd"], "#09090b") >= 3.0);
  assert.ok(contrastRatio(lightVars["--ec-focusBrd"], "#fbfbfb") >= 3.0);
  assert.ok(contrastRatio(lightVars["--ec-focusBrd"], "#ffffff") >= 3.0);
  assert.ok(starlightCss.includes("html:root:not([data-theme='light']) .expressive-code:not([data-theme='light'])"));
  assert.ok(starlightCss.includes("html:root[data-theme='light'] .expressive-code:not([data-theme='dark'])"));
  assert.ok(starlightCss.includes(".expressive-code pre:focus-visible"));

  const astroConfig = read("site", "astro.config.mjs");
  assert.ok(astroConfig.includes("alt: ''"), "Starlight logo alt should be empty (decorative next to title)");
  assert.ok(astroConfig.includes("Search: './src/components/Search.astro'"), "Starlight must wire Search override");
  assert.ok(
    astroConfig.includes("MarkdownContent: './src/components/MarkdownContent.astro'"),
    "Starlight must wire MarkdownContent override",
  );
  const searchOverride = read("site", "src", "components", "Search.astro");
  assert.ok(searchOverride.includes("site-search button[data-open-modal]"));
  const mdOverride = read("site", "src", "components", "MarkdownContent.astro");
  assert.ok(mdOverride.includes("wrapAccessibleTablesHtml"));

  const sitePkg = JSON.parse(read("site", "package.json"));
  const themeVer = sitePkg.dependencies["@mcptoolshop/site-theme"];
  assert.match(themeVer, /^\^2\.(4\.[1-9]|[5-9]\d*\.\d+)$/, `expected site-theme >=2.4.1, got ${themeVer}`);
  assert.equal(
    sitePkg.overrides?.["@astrojs/astro2tsx"],
    "0.1.5",
    "site/package.json must pin @astrojs/astro2tsx to 0.1.5 so astro check does not crash on 0.1.6",
  );
  const siteLock = JSON.parse(read("site", "package-lock.json"));
  const astro2tsxEntries = Object.entries(siteLock.packages || {}).filter(([k]) =>
    k.endsWith("node_modules/@astrojs/astro2tsx"),
  );
  assert.ok(astro2tsxEntries.length > 0, "site/package-lock.json must contain @astrojs/astro2tsx");
  for (const [k, pkg] of astro2tsxEntries) {
    assert.equal(pkg?.version, "0.1.5", `site/package-lock.json must lock ${k} at 0.1.5`);
  }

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
  assert.ok(dependabot.includes('interval: "monthly"'));
  assert.ok(dependabot.includes("open-pull-requests-limit: 3"));
  assert.ok(!dependabot.includes("open-pull-requests-limit: 0"), "Dependabot version updates must not be disabled");

  const ci = read(".github", "workflows", "ci.yml");
  assert.ok(ci.includes("persist-credentials: false"));
  assert.ok(ci.includes("workflow_call:"));
  assert.ok(ci.includes('python-version: ["3.11", "3.12"]'));
  assert.ok(ci.includes("timeout-minutes:"));
  assert.ok(ci.includes("site-check:"));
  assert.ok(ci.includes("npm audit --audit-level=low"));
  assert.ok(ci.includes("tests/test_a11y_static.mjs"));
  assert.ok(ci.includes("node app/build.mjs"));
  assert.ok(ci.includes("git diff --exit-code app/dist/control-panel.html"));
  assert.ok(ci.includes("ruff format --check"));
  assert.ok(ci.includes("mypy executor verify.py"));
  assert.ok(ci.includes("(ci|pages)\\.yml"), "ci.yml site change filter must include pages.yml");
  assert.ok(ci.includes("runs-on: windows-latest"), "ci.yml must test Windows locking/paths on windows-latest");
  for (const m of ci.matchAll(/uses:\s*([^\s#]+)/g)) {
    assert.match(m[1], /@[0-9a-f]{40}$/, `unpinned action in ci.yml: ${m[1]}`);
  }

  const pages = read(".github", "workflows", "pages.yml");
  assert.ok(pages.includes("persist-credentials: false"));
  assert.ok(pages.includes("cancel-in-progress: false"));
  assert.ok(pages.includes("timeout-minutes:"));
  assert.ok(pages.includes("cache: 'npm'"));
  assert.ok(pages.includes("npm audit --audit-level=low"), "pages.yml must audit site dependencies before deploy");
  assert.ok(pages.includes("npm run check"));

  const release = read(".github", "workflows", "release.yml");
  assert.ok(release.includes("verify:"));
  assert.ok(release.includes("uv run --no-sync pytest -W error"));
  assert.ok(release.includes("uv run --no-sync mypy executor verify.py"));
  assert.ok(release.includes("node app/build.mjs"));
  assert.ok(release.includes("build:"));
  assert.ok(release.includes("stage-draft:"));
  assert.ok(release.includes("publish-npm:"));
  assert.ok(release.includes("publish-release:"));
  assert.ok(release.includes("dry_run:"));
  assert.ok(release.includes("needs: [verify, stage-draft]"), "publish-npm must wait for stage-draft");
  assert.ok(release.includes("needs: [verify, stage-draft, publish-npm]"), "publish-release must seal after npm publish");
  assert.ok(release.includes("upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9"));
  assert.ok(release.includes("download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333"));
  assert.ok(release.includes("persist-credentials: false"));
  // Verify every external `uses:` is pinned by a 40-char SHA (local ./.github/workflows/* calls cannot take @sha)
  for (const m of release.matchAll(/uses:\s*([^\s#]+)/g)) {
    if (m[1].startsWith("./")) continue;
    assert.match(m[1], /@[0-9a-f]{40}$/, `unpinned action in release.yml: ${m[1]}`);
  }
});

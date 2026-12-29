import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";
import fc from "fast-check";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

function loadControlPanel() {
  const elements = new Map();
  const makeEl = (tag = "div") => ({
    tagName: tag.toUpperCase(),
    dataset: {},
    style: {},
    attrs: {},
    className: "",
    innerHTML: "",
    textContent: "",
    hidden: false,
    open: false,
    isConnected: true,
    classList: {
      set: new Set(),
      add(c) { this.set.add(c); },
      remove(c) { this.set.delete(c); },
      contains(c) { return this.set.has(c); },
    },
    setAttribute(k, v) { this.attrs[k] = String(v); },
    getAttribute(k) { return this.attrs[k] ?? null; },
    removeAttribute(k) { delete this.attrs[k]; },
    addEventListener() {},
    querySelector() { return null; },
    querySelectorAll() { return []; },
    focus() { ctx.document.activeElement = this; },
  });
  const ctx = {
    console,
    Math,
    Date,
    Number,
    String,
    Array,
    Object,
    Set,
    Map,
    JSON,
    RegExp,
    Error,
    Promise,
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
    requestAnimationFrame: () => 0,
    CSS: { escape: (s) => String(s).replace(/["\\]/g, "\\$&") },
    localStorage: { getItem: () => null, setItem: () => {} },
    document: {
      readyState: "loading",
      activeElement: null,
      body: makeEl("body"),
      addEventListener: () => {},
      querySelector: (sel) => elements.get(sel) || null,
      querySelectorAll: () => [],
      getElementById: (id) => elements.get("#" + id) || null,
      documentElement: { dataset: {} },
    },
    window: undefined,
    _elements: elements,
    _makeEl: makeEl,
  };
  vm.createContext(ctx);
  for (const file of ["data.js", "engine.js", "ui.js"]) {
    const code = fs.readFileSync(path.join(ROOT, "app", file), "utf8");
    vm.runInContext(code, ctx, { filename: file });
  }
  ctx.esc = vm.runInContext("esc", ctx);
  ctx.STATE = vm.runInContext("STATE", ctx);
  ctx.ICON = vm.runInContext("ICON", ctx);
  ctx.RECIPES = vm.runInContext("RECIPES", ctx);
  return ctx;
}

const ui = loadControlPanel();

test("esc neutralizes HTML/attribute metacharacters for arbitrary strings", () => {
  fc.assert(
    fc.property(fc.string(), (raw) => {
      const out = ui.esc(raw);
      assert.equal(typeof out, "string");
      assert.ok(!out.includes("<"), "escaped output must not contain raw <");
      assert.ok(!out.includes(">"), "escaped output must not contain raw >");
      assert.ok(!out.includes('"'), "escaped output must not contain raw double quotes");
      assert.ok(!out.includes("'"), "escaped output must not contain raw single quotes");
    }),
    { numRuns: 200 },
  );
});

test("cmpVer satisfies reflexivity and antisymmetry", () => {
  const verArb = fc
    .array(fc.integer({ min: 0, max: 999 }), { minLength: 1, maxLength: 4 })
    .map((parts) => parts.join("."));

  fc.assert(
    fc.property(verArb, verArb, (a, b) => {
      assert.equal(ui.cmpVer(a, a), 0);
      assert.equal(ui.cmpVer(a, b) || 0, (-ui.cmpVer(b, a)) || 0);
    }),
    { numRuns: 200 },
  );
});

test("kindMeta and activeBaseline never throw on fuzzed recipe shapes", () => {
  const baselineArb = fc.record({
    model: fc.option(fc.string(), { nil: null }),
    value: fc.double({ min: 0, max: 1e6, noNaN: true }),
    unit: fc.string(),
    bound: fc.constantFrom("lower", "upper"),
  });
  const recipeArb = fc.record({
    id: fc.string(),
    name: fc.string(),
    kind: fc.oneof(
      fc.constantFrom("launchable-server", "batch-producer", "modifier", "router-fleet"),
      fc.string(),
    ),
    backend: fc.option(fc.string(), { nil: null }),
    axis: fc.string(),
    blurb: fc.string(),
    params: fc.constant([]),
    baselines: fc.array(baselineArb, { maxLength: 3 }),
    trust: fc.constant({
      verified: false,
      verifiedSource: null,
      resolvable: "unchecked",
      failingPin: null,
      resolveFix: null,
      commercial: "yes",
      license: "MIT",
    }),
    deltas: fc.constant([]),
    upstreams: fc.constant([]),
  });

  fc.assert(
    fc.property(recipeArb, (r) => {
      const km = ui.kindMeta(r);
      assert.equal(typeof km.label, "string");
      const base = ui.activeBaseline(r);
      assert.equal(typeof base.bound, "string");
      const html = ui.card(r, r.id);
      assert.ok(!html.toLowerCase().includes("<script"), "card HTML must escape recipe fields");
    }),
    { numRuns: 150 },
  );
});

test("control-panel standalone build contains no unescaped inline script closers", () => {
  const html = fs.readFileSync(path.join(ROOT, "app", "dist", "control-panel.html"), "utf8");
  const segments = html.split("<script>").slice(1);
  assert.ok(segments.length >= 3, "expected inlined data, engine, and ui scripts");
  for (const seg of segments) {
    const endIdx = seg.indexOf("</script>");
    assert.ok(endIdx > 0, "expected closing script tag for inlined script");
    const body = seg.slice(0, endIdx);
    assert.ok(!body.includes("<!--"), "inlined script must escape HTML comment opener");
  }
});

test("a11y: catalog cards have no focusable trust badges while detail badges remain focusable", () => {
  const recipe = ui.RECIPES[0];
  const cardHtml = ui.card(recipe, recipe.id);
  assert.equal((cardHtml.match(/class="badge /g) || []).length, 3);
  assert.ok(!cardHtml.includes('tabindex="0"\n'), "catalog badges should not have tabindex=0");
  // Only the card button itself should carry tabindex="0"
  assert.equal((cardHtml.match(/tabindex="0"/g) || []).length, 1);

  const detailBadges = ui.trustBadges(recipe, true);
  assert.equal((detailBadges.match(/tabindex="0"/g) || []).length, 3);
});

test("a11y: all ICON SVGs carry aria-hidden and focusable=false", () => {
  const keys = Object.keys(ui.ICON);
  assert.equal(keys.length, 11);
  for (const k of keys) {
    const svg = ui.ICON[k];
    assert.ok(svg.includes('aria-hidden="true"'), `ICON.${k} missing aria-hidden="true"`);
    assert.ok(svg.includes('focusable="false"'), `ICON.${k} missing focusable="false"`);
  }
});

test("a11y: index.html landmarks, headings, #exec and #sr-status semantics", () => {
  const html = fs.readFileSync(path.join(ROOT, "app", "index.html"), "utf8");
  assert.ok(html.includes('class="skip-link" href="#main"'));
  assert.ok(html.includes('<main class="main" id="main" tabindex="-1">'));
  assert.ok(html.includes('<h1 class="brand-name">'));
  assert.ok(html.includes('id="sr-status" class="sr-only" role="status" aria-live="polite" aria-atomic="true"'));
  const detailLine = html.split("\n").find((l) => l.includes('id="detail"')) || "";
  assert.ok(!detailLine.includes("aria-live"), "#detail must not carry aria-live");
  const roLine = html.split("\n").find((l) => l.includes('id="readonly-banner"')) || "";
  assert.ok(!roLine.includes('role="status"'), "#readonly-banner must not carry role=status");
  const execLine = html.split("\n").find((l) => l.includes('id="exec"')) || "";
  assert.ok(!execLine.includes("aria-label="), "#exec must rely on visible text label");
  assert.ok(execLine.includes('aria-pressed="true"'));
});

test("a11y: renderChrome syncs #exec aria-pressed and #sr-status announces filter count", () => {
  const local = loadControlPanel();
  const appEl = local._makeEl("div");
  const execLabel = local._makeEl("span");
  const execEl = local._makeEl("button");
  execEl.querySelector = (s) => (s === ".exec-label" ? execLabel : null);
  const roEl = local._makeEl("div");
  const themeIco = local._makeEl("span");
  const srEl = local._makeEl("div");
  local._elements.set("#app", appEl);
  local._elements.set("#exec", execEl);
  local._elements.set("#readonly-banner", roEl);
  local._elements.set("#theme-ico", themeIco);
  local._elements.set("#sr-status", srEl);

  local.STATE.online = false;
  local.renderChrome();
  assert.equal(execEl.getAttribute("aria-pressed"), "false");
  assert.equal(roEl.hidden, false);

  local.STATE.online = true;
  local.renderChrome();
  assert.equal(execEl.getAttribute("aria-pressed"), "true");
  assert.equal(roEl.hidden, true);

  local.announceFilterCount(0);
  assert.match(srEl.textContent, /^\d+ recipes? shown$/);
});

test("a11y: meters, progressbar, detail heading/back button, offline ANDON buttons, and dialog modal", () => {
  const local = loadControlPanel();
  const server = local.RECIPES.find((r) => r.kind === "launchable-server");
  const gaugesHtml = local.serverGauges(server, {
    telemetry: {
      axis: "tok_s",
      baseline: server.baselines[0],
      value: server.baselines[0].value + 10,
      history: [server.baselines[0].value],
      vram: 18.4,
      vramCeiling: 32,
      temp: 60,
      power: 300,
    },
  });
  assert.ok(gaugesHtml.includes('role="meter"'));
  assert.ok(gaugesHtml.includes('aria-label="VRAM usage in GB"'));
  assert.ok(gaugesHtml.includes('aria-valuenow="18.4"'));
  assert.ok(gaugesHtml.includes('aria-valuemax="32"'));

  const producer = local.RECIPES.find((r) => r.kind === "batch-producer");
  const prodHtml = local.instrument(producer, {
    state: "done",
    steps: [{ dur: 1000 }],
    telemetry: { bpw: 4.5, bpwCeil: 4.6 },
    fileHash: "sha256:abc",
  });
  assert.ok(prodHtml.includes('role="meter"'));
  assert.ok(prodHtml.includes('aria-label="Bits per weight"'));
  assert.ok(prodHtml.includes('aria-valuenow="4.5"'));

  const stepsHtml = local.stepsList({
    steps: [{ label: "Quantizing", cmd: "llama-quantize", status: "active", progress: true, _progress: 0.42 }],
  });
  assert.ok(stepsHtml.includes('role="progressbar"'));
  assert.ok(stepsHtml.includes('aria-valuenow="42"'));
  assert.ok(stepsHtml.includes('aria-valuemax="100"'));

  // renderDetail includes mobile back button and h2 heading
  const detailEl = local._makeEl("section");
  local._elements.set("#detail", detailEl);
  local.STATE.selectedId = server.id;
  local.renderDetail(false);
  assert.ok(detailEl.innerHTML.includes('data-act="back-to-catalog"'));
  assert.ok(detailEl.innerHTML.includes('<h2 class="dh-title mt8">'));

  // andonBanner disables .needs-exec buttons when offline
  const inst = {
    ledger: [{ id: "shim", label: "shim", cmd: "rm shim", postState: "clean" }],
    andon: {
      expected: "ok",
      because: "pin gone",
      pin: "cu128",
      recovery: { label: "Re-resolve", event: "reResolve" },
    },
  };
  local.STATE.online = false;
  const offlineAndon = local.andonBanner(server, inst);
  assert.equal((offlineAndon.match(/disabled/g) || []).length, 2);
  local.STATE.online = true;
  const onlineAndon = local.andonBanner(server, inst);
  assert.ok(!onlineAndon.includes("disabled"));

  // renderModal uses native <dialog> with alertdialog + aria-modal + h2
  const modalHost = local._makeEl("div");
  local._elements.set("#modal-host", modalHost);
  local.STATE.instances[server.id] = { pid: "0x123" };
  local.STATE.modal = { type: "stop", recipeId: server.id, onConfirm: () => {} };
  local.renderModal();
  assert.ok(modalHost.innerHTML.includes("<dialog "));
  assert.ok(modalHost.innerHTML.includes('role="alertdialog"'));
  assert.ok(modalHost.innerHTML.includes('aria-modal="true"'));
  assert.ok(modalHost.innerHTML.includes('<h2 class="modal-h" id="m-h">'));

  // Live-tick patchers return true without rewriting #detail when recipe is in background
  local.STATE.selectedId = producer.id;
  assert.equal(local.patchStepProgress(server, { state: "producing", steps: [] }), true);
  assert.equal(local.patchTelemetry(server, { state: "measuring", telemetry: null }), true);
});

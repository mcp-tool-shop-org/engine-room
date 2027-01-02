import test from "node:test";
import assert from "node:assert/strict";
import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";
import fc from "fast-check";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

function loadControlPanel({ storageThrows = false } = {}) {
  const elements = new Map();
  const listeners = new Map();
  const makeEl = (tag = "div") => ({
    tagName: tag.toUpperCase(),
    id: "",
    dataset: {},
    style: {},
    attrs: {},
    className: "",
    innerHTML: "",
    textContent: "",
    value: "",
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
    closest() { return null; },
    querySelector() { return null; },
    querySelectorAll() { return []; },
    appendChild() {},
    replaceWith() {},
    focus() { ctx.document.activeElement = this; },
  });
  const localStorageMock = storageThrows
    ? {
        getItem() { throw new Error("SecurityError: storage blocked"); },
        setItem() { throw new Error("SecurityError: storage blocked"); },
      }
    : { getItem: () => null, setItem: () => {} };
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
    localStorage: localStorageMock,
    document: {
      readyState: "loading",
      activeElement: null,
      body: makeEl("body"),
      addEventListener: (type, fn) => {
        if (!listeners.has(type)) listeners.set(type, []);
        listeners.get(type).push(fn);
      },
      createElement: (tag) => ({
        tagName: tag.toUpperCase(),
        style: {},
        attrs: {},
        innerHTML: "",
        content: { firstElementChild: makeEl("div") },
        setAttribute(k, v) { this.attrs[k] = String(v); },
        remove() {},
      }),
      querySelector: (sel) => elements.get(sel) || null,
      querySelectorAll: () => [],
      getElementById: (id) => elements.get("#" + id) || null,
      documentElement: { dataset: {} },
    },
    window: undefined,
    _elements: elements,
    _listeners: listeners,
    _makeEl: makeEl,
  };
  vm.createContext(ctx);
  for (const file of ["data.js", "engine.js", "ui.js"]) {
    const code = fs.readFileSync(path.join(ROOT, "app", file), "utf8");
    vm.runInContext(code, ctx, { filename: file });
  }
  ctx.esc = vm.runInContext("esc", ctx);
  ctx.STATE = vm.runInContext("STATE", ctx);
  ctx.SIM = vm.runInContext("SIM", ctx);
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

test("control-panel standalone build parses cleanly via node:vm, preserves selEsc, and matches CSP hashes", () => {
  const srcHtml = fs.readFileSync(path.join(ROOT, "app", "index.html"), "utf8");
  assert.match(srcHtml, /http-equiv="Content-Security-Policy"/);
  assert.match(srcHtml, /script-src 'self'/);
  assert.ok(!srcHtml.includes("script-src 'unsafe-inline'"));
  assert.ok(!srcHtml.toLowerCase().includes("<script>"), "index.html must not contain inline scripts");

  const html = fs.readFileSync(path.join(ROOT, "app", "dist", "control-panel.html"), "utf8");
  assert.ok(html.includes("'\\\\$&'"), "selEsc replacement must preserve literal '\\$&'");
  const cspMatch = html.match(/http-equiv="Content-Security-Policy"\s+content="([^"]+)"/);
  assert.ok(cspMatch, "standalone bundle must include CSP meta tag");
  const csp = cspMatch[1];
  assert.ok(!/script-src[^;]*'unsafe-inline'/.test(csp), "standalone CSP script-src must not allow unsafe-inline");

  const scripts = [];
  const openTag = "<script>";
  const closeTag = "</script>";
  let cursor = 0;
  while (true) {
    const start = html.indexOf(openTag, cursor);
    if (start === -1) break;
    const bodyStart = start + openTag.length;
    const end = html.indexOf(closeTag, bodyStart);
    assert.ok(end !== -1, "unterminated inline script tag in standalone bundle");
    scripts.push(html.slice(bodyStart, end));
    cursor = end + closeTag.length;
  }
  assert.equal(scripts.length, 3, "expected 3 inlined scripts (data, engine, ui)");
  for (let i = 0; i < scripts.length; i++) {
    const body = scripts[i];
    assert.ok(!body.includes("<!--"), "inlined script must escape HTML comment opener");
    assert.doesNotThrow(() => new vm.Script(body, { filename: `bundle-script-${i}.js` }));
    const digest = crypto.createHash("sha256").update(body, "utf8").digest("base64");
    assert.ok(csp.includes(`'sha256-${digest}'`), `CSP missing SHA-256 hash for inline script ${i}`);
  }
});

test("security: instrument and card escape arbitrary telemetry and delta strings", () => {
  const local = loadControlPanel();
  const modifier = local.RECIPES.find((r) => r.kind === "modifier");
  const producer = local.RECIPES.find((r) => r.kind === "batch-producer");
  const xssArb = fc.oneof(
    fc.constant('<img src=x onerror="alert(1)">'),
    fc.constant('</script><script>alert(1)</script>'),
    fc.constant('" onmouseover="alert(1)" x="'),
    fc.string(),
  );

  fc.assert(
    fc.property(xssArb, xssArb, (a, b) => {
      const modHtml = local.instrument(modifier, {
        state: "applied",
        steps: [],
        telemetry: { delta: [{ at: a, pct: b }] },
      });
      assert.ok(!modHtml.toLowerCase().includes("<script"), "modifier instrument must escape <script");
      assert.ok(!modHtml.toLowerCase().includes("<img"), "modifier instrument must escape <img");
      assert.ok(!modHtml.includes("NaN%"), "modifier bar width must not produce NaN%");

      const prodHtml = local.instrument(producer, {
        state: "done",
        steps: [{ dur: 1000 }],
        telemetry: { bpw: a, bpwCeil: b },
        fileHash: "sha256:test",
      });
      assert.ok(!prodHtml.toLowerCase().includes("<script"), "producer instrument must escape <script");
      assert.ok(!prodHtml.toLowerCase().includes("<img"), "producer instrument must escape <img");
      assert.ok(!prodHtml.includes("NaN%"), "producer meter width must not produce NaN%");

      const cardHtml = local.card({ ...modifier, deltas: [{ at: a, pct: b }] }, modifier.id);
      assert.ok(!cardHtml.toLowerCase().includes("<script"), "card delta must escape <script");
      assert.ok(!cardHtml.toLowerCase().includes("<img"), "card delta must escape <img");
    }),
    { numRuns: 80 },
  );
});

test("robustness: zero-baseline gauges, dynamic router upstreams, rollback guard, storage error, unknown IDs", () => {
  const local = loadControlPanel({ storageThrows: true });
  const server = local.RECIPES.find((r) => r.kind === "launchable-server");

  // 1) Zero baseline and zero VRAM ceiling never emit NaN or Infinity
  const gHtml = local.serverGauges(server, {
    telemetry: {
      axis: "tok_s",
      baseline: { model: "M", value: 0, unit: "tok/s", bound: "lower" },
      value: 100,
      history: [100],
      vram: 10,
      vramCeiling: 0,
      temp: 50,
      power: 200,
    },
  });
  assert.ok(!gHtml.includes("NaN"));
  assert.ok(!gHtml.includes("Infinity"));

  // 2) Dynamic router-fleet upstreams (0, 1, and 3 upstreams)
  const router = local.RECIPES.find((r) => r.kind === "router-fleet");
  assert.equal(local.runPlan({ ...router, upstreams: [] }).steps.length, 1);
  assert.equal(local.runPlan({ ...router, upstreams: [{ id: "u1", name: "U1", order: 1 }] }).steps.length, 2);
  assert.equal(
    local.runPlan({
      ...router,
      upstreams: [
        { id: "u1", name: "U1", order: 1 },
        { id: "u2", name: "U2", order: 2 },
        { id: "u3", name: "U3", order: 3 },
      ],
    }).steps.length,
    4,
  );

  // 3) SIM.rollback guards overlapping calls while busy and shares _replayLedger with _teardown
  const timers = [];
  local.setTimeout = (fn, ms) => { timers.push({ fn, ms }); return timers.length; };
  local.clearTimeout = () => {};
  const appEl = local._makeEl("div");
  const execEl = local._makeEl("button");
  execEl.querySelector = () => local._makeEl("span");
  local._elements.set("#app", appEl);
  local._elements.set("#exec", execEl);
  local._elements.set("#readonly-banner", local._makeEl("div"));
  local._elements.set("#theme-ico", local._makeEl("span"));
  local._elements.set("#catalog", local._makeEl("div"));
  local._elements.set("#catalog-state", local._makeEl("div"));
  local._elements.set("#detail", local._makeEl("section"));
  local._elements.set("#modal-host", local._makeEl("div"));
  local._elements.set("#toasts", local._makeEl("div"));

  const inst = local.ensureInstance(server);
  inst.state = "halted";
  inst.andon = { expected: "x", because: "y", recovery: { label: "r", event: "reResolve" } };
  inst.ledger = [{ id: "a", label: "A", cmd: "a", postState: "clean" }];
  local.SIM.rollback(server);
  assert.equal(inst.state, "rolling-back");
  assert.equal(inst.andon, null);
  assert.equal(timers.length, 1);
  assert.equal(timers[0].ms, 400);
  // Second rollback click while busy must be ignored (no extra timers)
  local.SIM.rollback(server);
  assert.equal(timers.length, 1);

  // _teardown uses 500ms initial delay and clears pid/andon/lineage on finish
  timers.length = 0;
  inst.state = "ready";
  inst.pid = "0x123";
  inst.lineage = { from: "a", to: "b" };
  inst.ledger = [{ id: "stop", label: "Stop", cmd: "stop", postState: "clean" }];
  local.SIM._teardown(server, inst);
  assert.equal(inst.state, "tearing-down");
  assert.equal(timers[0].ms, 500);
  timers[0].fn(); // step(0)
  timers[1].fn(); // step(1) -> done
  assert.equal(inst.state, "idle");
  assert.equal(inst.pid, null);
  assert.equal(inst.lineage, null);

  // 4) Restricted localStorage never throws in boot() or safeStorageSet()
  assert.doesNotThrow(() => local.boot());
  assert.equal(local.STATE.theme, "dark");
  assert.doesNotThrow(() => local.safeStorageSet("er-theme", "light"));

  // 5) Unknown recipe ID in click and input handlers never throws
  const clickFn = local._listeners.get("click")[0];
  const inputFn = local._listeners.get("input")[0];
  const badBtn = { dataset: { act: "preflight", id: "nonexistent-recipe" }, closest: () => badBtn };
  assert.doesNotThrow(() => clickFn({ target: badBtn }));
  const badInput = { dataset: { act: "param", id: "nonexistent-recipe", key: "port" }, value: "9999", closest: () => badInput };
  assert.doesNotThrow(() => inputFn({ target: badInput }));
});

test("a11y: modal focus restore, sibling catalog-state, locked-field button, and workflow patching", () => {
  const local = loadControlPanel();
  const server = local.RECIPES.find((r) => r.kind === "launchable-server");

  // 1) renderCatalog renders empty/error states into #catalog-state, keeping #catalog listbox clean
  const catEl = local._makeEl("div");
  const catStateEl = local._makeEl("div");
  local._elements.set("#catalog", catEl);
  local._elements.set("#catalog-state", catStateEl);
  local.renderCatalog(); // booting=true -> skeletons in #catalog-state
  assert.equal(catEl.innerHTML, "");
  assert.equal(catEl.hidden, true);
  assert.equal(catStateEl.hidden, false);
  assert.ok(catStateEl.innerHTML.includes("skeleton"));

  // 2) configForm renders locked button outside <label> with aria-describedby
  const formHtml = local.configForm(server);
  assert.ok(formHtml.includes('<div class="field-head"><label for='));
  assert.ok(formHtml.includes('<button type="button" class="lock has-tip"'));
  assert.ok(formHtml.includes('aria-describedby="tip-'));
  assert.ok(!/<label[^>]*>[\s\S]*tabindex="0"[\s\S]*<\/label>/.test(formHtml));

  // 3) openModal/closeModal preserves opener focus without wiping #detail
  const modalHost = local._makeEl("div");
  local._elements.set("#modal-host", modalHost);
  local.STATE.instances[server.id] = { pid: "0x999" };
  const opener = local._makeEl("button");
  opener.id = "stop-btn";
  opener.focus();
  assert.equal(local.document.activeElement, opener);
  local.openModal({ type: "stop", recipeId: server.id, onConfirm: () => {} });
  assert.ok(modalHost.innerHTML.includes("<dialog "));
  local.closeModal();
  assert.equal(local.document.activeElement, opener);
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

test("a11y: theme toggle state, fleet table scroll/scopes, config error alerts, and focus restoration", () => {
  const local = loadControlPanel();
  const appEl = local._makeEl("div");
  const execLabel = local._makeEl("span");
  const execEl = local._makeEl("button");
  execEl.querySelector = (s) => (s === ".exec-label" ? execLabel : null);
  const themeBtn = local._makeEl("button");
  themeBtn.id = "theme-toggle";
  const themeIco = local._makeEl("span");
  const roEl = local._makeEl("div");
  const srEl = local._makeEl("div");
  const mainEl = local._makeEl("main");
  const catEl = local._makeEl("div");
  const catStateEl = local._makeEl("div");
  const detailEl = local._makeEl("section");
  const searchEl = local._makeEl("input");
  searchEl.id = "search";
  const backBtn = local._makeEl("button");
  const actionBtn = local._makeEl("button");
  const cardBtn = local._makeEl("button");

  local._elements.set("#app", appEl);
  local._elements.set("#exec", execEl);
  local._elements.set("#theme-toggle", themeBtn);
  local._elements.set("#theme-ico", themeIco);
  local._elements.set("#readonly-banner", roEl);
  local._elements.set("#sr-status", srEl);
  local._elements.set("#main", mainEl);
  local._elements.set("#catalog", catEl);
  local._elements.set("#catalog-state", catStateEl);
  local._elements.set("#detail", detailEl);
  local._elements.set("#search", searchEl);
  local._elements.set("#detail .detail-back", backBtn);
  local._elements.set("#detail .action-row button:not(:disabled)", actionBtn);

  // 1) Theme toggle updates aria-pressed and dynamic aria-label
  local.STATE.theme = "dark";
  local.renderChrome();
  assert.equal(themeBtn.getAttribute("aria-pressed"), "false");
  assert.equal(themeBtn.getAttribute("aria-label"), "Switch to light theme");
  local.STATE.theme = "light";
  local.renderChrome();
  assert.equal(themeBtn.getAttribute("aria-pressed"), "true");
  assert.equal(themeBtn.getAttribute("aria-label"), "Switch to dark theme");

  // 2) Router fleet table has keyboard-focusable scroll region and scope="col" headers
  const router = local.RECIPES.find((r) => r.kind === "router-fleet");
  const fleetHtml = local.instrument(router, {
    state: "ready",
    steps: [],
    telemetry: { upstreams: [{ name: "Llama", order: 1, required: true, health: "green" }] },
  });
  assert.ok(fleetHtml.includes('tabindex="0" role="region"'));
  assert.equal((fleetHtml.match(/<th scope="col">/g) || []).length, 4);

  // 3) Invalid config state emits role="alert" + aria-invalid/aria-describedby field link
  const modifier = local.RECIPES.find((r) => r.kind === "modifier" && r.conflictsWhen);
  assert.ok(modifier, "expected modifier recipe with conflictsWhen");
  const conflictMatch = modifier.conflictsWhen.match(/==\s*([a-z0-9_]+)/i);
  const badTarget = local.RECIPES.find((r) => r.backend === conflictMatch[1]) || {
    ...local.RECIPES[0],
    id: "synthetic-conflict-target",
    backend: conflictMatch[1],
  };
  if (!local.RECIPES.includes(badTarget)) local.RECIPES.push(badTarget);
  local.draftFor(modifier).target = badTarget.id;
  const val = local.validateDraft(modifier);
  assert.equal(val.ok, false);
  assert.equal(val.field, "target");
  const formHtml = local.configForm(modifier);
  const rowHtml = local.actionRow(modifier, null);
  assert.ok(rowHtml.includes(`id="action-err-${modifier.id}"`));
  assert.ok(rowHtml.includes('role="alert"'));
  assert.ok(formHtml.includes('aria-invalid="true"'));
  assert.ok(formHtml.includes(`aria-describedby="action-err-${modifier.id}"`));

  // 4) Focus restoration on selectRecipe (desktop + narrow), clear-filters, and Andon deselect
  const firstRecipe = local.RECIPES[0];
  local._elements.set(`.card[data-id="${firstRecipe.id}"]`, cardBtn);
  local.selectRecipe(firstRecipe.id);
  assert.equal(local.document.activeElement, cardBtn);

  local.window = { matchMedia: () => ({ matches: true }) };
  local.selectRecipe(firstRecipe.id);
  assert.equal(local.document.activeElement, backBtn);
  local.window = undefined;

  const clickFn = local._listeners.get("click")[0];
  const clearBtn = { dataset: { act: "clear-filters" }, closest: () => clearBtn };
  clickFn({ target: clearBtn });
  assert.equal(local.document.activeElement, searchEl);

  local.STATE.selectedId = firstRecipe.id;
  local.STATE.instances[firstRecipe.id] = { state: "halted", ledger: [], steps: [], andon: { expected: "a", because: "b", recovery: { label: "r", event: "reResolve" } } };
  const dismissBtn = { dataset: { act: "deselect" }, closest: () => dismissBtn };
  clickFn({ target: dismissBtn });
  assert.equal(local.document.activeElement, actionBtn);
});

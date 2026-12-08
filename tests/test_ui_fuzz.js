import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";
import fc from "fast-check";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

function loadControlPanel() {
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
      addEventListener: () => {},
      querySelector: () => null,
      querySelectorAll: () => [],
      getElementById: () => null,
      documentElement: { dataset: {} },
    },
    window: undefined,
  };
  vm.createContext(ctx);
  for (const file of ["data.js", "engine.js", "ui.js"]) {
    const code = fs.readFileSync(path.join(ROOT, "app", file), "utf8");
    vm.runInContext(code, ctx, { filename: file });
  }
  ctx.esc = vm.runInContext("esc", ctx);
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
      assert.equal(ui.cmpVer(a, b), -ui.cmpVer(b, a));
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

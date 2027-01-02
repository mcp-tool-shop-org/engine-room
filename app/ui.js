/* ============================================================================
 * engine-room — ui.js
 * Rendering + event wiring. render() is the single re-render entry point.
 * Interactions are realized via [data-act] delegation (see EVENT MAP in data.js).
 * ========================================================================== */

const $ = (s, r = document) => r.querySelector(s);
const esc = (s) => String(s).replace(/[&<>"']/g, c => ({ '&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;', "'":'&#39;' }[c]));
const selEsc = (s) => (typeof CSS !== 'undefined' && typeof CSS.escape === 'function')
  ? CSS.escape(String(s))
  : String(s).replace(/["\\]/g, '\\$&');
let booting = true;
let catalogError = false;   // set when the catalog GET fails (offline/read-only boot)

/* any filter narrowing the catalog right now? drives the empty-state copy:
 * "clear a filter" only makes sense when a filter is actually applied. */
function filtersActive() {
  const f = STATE.filters;
  return !!(f.q.trim() || f.kind || f.verified || f.resolvable || f.commercial);
}

let srTimer = null;
let modalOpener = null;
let modalOpenerDesc = null;

function safeStorageGet(key, fallback = null) {
  try {
    if (typeof localStorage === 'undefined') return fallback;
    const val = localStorage.getItem(key);
    return val === null ? fallback : val;
  } catch (_) {
    return fallback;
  }
}
function safeStorageSet(key, val) {
  try {
    if (typeof localStorage !== 'undefined') localStorage.setItem(key, val);
  } catch (_) {}
}

function captureFocusDescriptor(el) {
  if (!el || (typeof document !== 'undefined' && el === document.body)) return null;
  const desc = { selector: null, selStart: null, selEnd: null };
  if (el.id) {
    desc.selector = `#${selEsc(el.id)}`;
  } else if (el.dataset && el.dataset.act) {
    let sel = `[data-act="${selEsc(el.dataset.act)}"]`;
    if (el.dataset.id) sel += `[data-id="${selEsc(el.dataset.id)}"]`;
    if (el.dataset.key) sel += `[data-key="${selEsc(el.dataset.key)}"]`;
    desc.selector = sel;
  }
  if (typeof el.selectionStart === 'number') desc.selStart = el.selectionStart;
  if (typeof el.selectionEnd === 'number') desc.selEnd = el.selectionEnd;
  return desc.selector ? desc : null;
}

function restoreFocusDescriptor(desc) {
  if (!desc || !desc.selector || typeof document === 'undefined' || !document.querySelector) return false;
  const target = document.querySelector(desc.selector);
  if (!target || typeof target.focus !== 'function') return false;
  try {
    target.focus();
    if (desc.selStart != null && typeof target.setSelectionRange === 'function') {
      target.setSelectionRange(desc.selStart, desc.selEnd ?? desc.selStart);
    }
    return true;
  } catch (_) {
    return false;
  }
}

function announce(msg, debounceMs = 0) {
  if (srTimer) { clearTimeout(srTimer); srTimer = null; }
  const write = () => {
    const el = $('#sr-status');
    if (!el) return;
    el.textContent = msg;
  };
  if (debounceMs > 0) srTimer = setTimeout(write, debounceMs);
  else write();
}
function announceFilterCount(debounceMs = 0) {
  const n = filtered().length;
  announce(`${n} recipe${n === 1 ? '' : 's'} shown`, debounceMs);
}

/* ---------- badges ---------- */
function badge(cls, icon, label, tipTitle, tipMono, interactive = false) {
  const tip = tipTitle ? `<span class="tip"><span class="tip-k">${esc(tipTitle)}</span>${tipMono ? `<br><span class="mono">${esc(tipMono)}</span>` : ''}</span>` : '';
  const focusAttrs = interactive ? ` tabindex="0" role="note" aria-label="${esc(label)}. ${esc(tipTitle || '')} ${esc(tipMono || '')}"` : '';
  return `<span class="badge ${cls}"${focusAttrs}>${icon}<span>${esc(label)}</span>${tip}</span>`;
}
function trustBadges(r, interactive = false) {
  const t = r.trust; let h = '';
  h += t.verified
    ? badge('ok', ICON.check, 'verified', 'Claims grounded in a cited source', t.verifiedSource, interactive)
    : badge('gray', ICON.dash, 'unverified', 'No cited source backing the claims', null, interactive);
  h += t.resolvable === 'yes'
    ? badge('ok', ICON.check, 'resolvable', 'Pinned artifacts still install today', null, interactive)
    : t.resolvable === 'no'
      ? badge('bad', ICON.alert, "won't resolve", 'A pinned artifact no longer installs', t.failingPin, interactive)
      : badge('gray', ICON.dash, 'unchecked', 'Resolvability not yet probed', null, interactive);
  const cl = t.commercial === 'yes' ? 'ok' : t.commercial === 'conditional' ? 'warn' : 'bad';
  const lbl = t.commercial === 'yes' ? 'commercial' : t.commercial === 'conditional' ? 'conditional' : 'no commercial';
  h += badge(cl, ICON.scale, lbl, 'License', t.license, interactive);
  return h;
}

/* ---------- status pill ---------- */
function statusPill(inst) {
  if (!inst || inst.state === 'idle') return '';
  const busy = BUSY.has(inst.state);
  const label = inst.state.replace(/-/g, ' ');
  return `<span class="status-pill" data-s="${esc(inst.state)}" data-busy="${busy}"><span class="sdot"></span>${esc(label)}</span>`;
}

/* ---------- catalog ---------- */
function filtered() {
  const f = STATE.filters, q = f.q.trim().toLowerCase();
  return RECIPES.filter(r => {
    if (q && !(`${r.name} ${r.blurb} ${r.backend} ${r.kind}`.toLowerCase().includes(q))) return false;
    if (f.kind && r.kind !== f.kind) return false;
    if (f.verified && !r.trust.verified) return false;
    if (f.resolvable && r.trust.resolvable !== 'yes') return false;
    if (f.commercial && r.trust.commercial !== 'yes') return false;
    return true;
  });
}
function card(r, tabStopId) {
  const inst = Object.hasOwn(STATE.instances, r.id) ? STATE.instances[r.id] : null;
  const running = inst && inst.state !== 'idle';
  const km = kindMeta(r);
  const base = r.baselines[0];
  const lastDelta = r.deltas && r.deltas[r.deltas.length - 1];
  const baseTxt = r.kind === 'modifier'
    ? (lastDelta ? `Δ +${esc(lastDelta.pct)}% @ ${esc(lastDelta.at)}` : 'no delta yet')
    : r.kind === 'router-fleet'
      ? `${(r.upstreams || []).length} upstreams`
      : base ? `${esc(base.value)} <b>${esc(base.unit)}</b>` : '';
  const selected = STATE.selectedId === r.id;
  // Roving tabindex: exactly ONE option is a tab stop (tabStopId — the selected
  // option, else the first VISIBLE card). Tab lands on the catalog once, then
  // arrows move selection + real focus. The listbox container is NOT a tab stop.
  const rovingTab = r.id === tabStopId ? '0' : '-1';
  return `<button class="card needs-exec-soft" role="option" aria-selected="${selected}" tabindex="${rovingTab}" data-running="${!!running}" data-act="select" data-id="${esc(r.id)}">
    <div class="card-top">
      <span class="kind-tag" data-kind="${esc(r.kind)}">${esc(km.label)}</span>
      <span class="card-name">${esc(r.name)}</span>
      ${statusPill(inst)}
    </div>
    <div class="card-blurb">${esc(r.blurb)}</div>
    <div class="badges">${trustBadges(r, false)}</div>
    <div class="card-foot">
      <span class="lane">${esc(r.backend || 'inherits target')}</span>
      <span class="baseline-mini">${baseTxt}</span>
    </div>
  </button>`;
}
function renderCatalog() {
  const wrap = $('#catalog');
  if (!wrap) return;
  const stateEl = $('#catalog-state');
  const showState = (html) => {
    if (stateEl) {
      wrap.innerHTML = '';
      wrap.hidden = true;
      stateEl.innerHTML = html;
      stateEl.hidden = false;
    } else {
      wrap.innerHTML = html;
    }
  };
  // load FAILED: the catalog GET never arrived — show an error + Retry, never a
  // permanent skeleton. (realizes the brief's offline/read-only failure path)
  if (catalogError) {
    showState(`<div class="empty-state empty-error" role="alert">${ICON.alert}
      <div style="font-weight:600;color:var(--ink)">Couldn't load the catalog</div>
      <div class="tiny">The recipe catalog request failed — the executor may be offline. Recipes, baselines, and trust signals all come from this GET.</div>
      <button class="btn btn-cyan mt12" data-act="retry-catalog">${ICON.plug} Retry</button></div>`);
    return;
  }
  if (booting) {
    showState(Array.from({ length: 4 }).map(() =>
      `<div class="card" aria-hidden="true"><div class="skeleton" style="height:14px;width:60%"></div><div class="skeleton" style="height:12px;width:90%"></div><div class="skeleton" style="height:22px;width:50%"></div></div>`).join(''));
    return;
  }
  const list = filtered();
  if (!list.length) {
    // distinguish "your filter hid everything" from "the catalog is genuinely empty"
    if (filtersActive()) {
      showState(`<div class="empty-state">${ICON.empty}<div style="font-weight:600;color:var(--ink-dim)">No recipes match</div><div class="tiny">Clear a filter to widen the catalog.</div>
        <button class="btn btn-ghost mt12" data-act="clear-filters">Clear all filters</button></div>`);
    } else {
      showState(`<div class="empty-state empty-error" role="alert">${ICON.alert}<div style="font-weight:600;color:var(--ink)">No recipes available</div>
        <div class="tiny">The catalog loaded but is empty — no recipes were returned. This is unusual; re-fetching may help.</div>
        <button class="btn btn-cyan mt12" data-act="retry-catalog">${ICON.plug} Retry</button></div>`);
    }
    return;
  }
  if (stateEl) {
    stateEl.innerHTML = '';
    stateEl.hidden = true;
    wrap.hidden = false;
  }
  // the single roving tab stop: the selected option if it's visible, else the
  // first visible card. Guarantees exactly one tabindex=0 option in the listbox.
  const selectedVisible = list.some(r => r.id === STATE.selectedId);
  const tabStopId = selectedVisible ? STATE.selectedId : list[0].id;
  wrap.innerHTML = list.map(r => card(r, tabStopId)).join('');
}

/* ---------- gauges ---------- */
function sparkline(history, baselineV, breachLow) {
  if (!history.length) return '';
  const all = history.concat([baselineV]);
  const min = Math.min(...all) * 0.97, max = Math.max(...all) * 1.03, span = (max - min) || 1;
  const y = v => 44 - ((v - min) / span) * 40 + 2;
  const stepX = history.length > 1 ? 100 / (history.length - 1) : 0;
  const pts = history.map((v, i) => `${(i * stepX).toFixed(1)},${y(v).toFixed(1)}`);
  const last = history[history.length - 1];
  const breach = breachLow && last < baselineV;
  return `<svg class="spark" viewBox="0 0 100 48" preserveAspectRatio="none" aria-hidden="true" focusable="false">
    <path class="fill" d="M0,46 ${pts.map(p => 'L' + p).join(' ')} L100,46 Z"/>
    <line class="base-line" x1="0" x2="100" y1="${y(baselineV).toFixed(1)}" y2="${y(baselineV).toFixed(1)}"/>
    <polyline class="trace ${breach ? 'breach' : ''}" points="${pts.join(' ')}"/>
  </svg>`;
}
function formatAxisDelta(value, baseVal, breachAxis) {
  if (breachAxis) return 'BELOW baseline';
  const v = Number(value), b = Number(baseVal);
  if (!Number.isFinite(v) || !Number.isFinite(b) || b <= 0) return 'vs bound —';
  return '+' + Math.round((v / b - 1) * 100) + '% vs bound';
}
function safeRatioPct(num, den) {
  const n = Number(num), d = Number(den);
  if (!Number.isFinite(n) || !Number.isFinite(d) || d <= 0) return 0;
  return Math.min(100, Math.max(0, (n / d) * 100));
}
function serverGauges(r, inst) {
  const t = inst.telemetry; if (!t) return '';
  const baseVal = Number(t.baseline && t.baseline.value);
  const breachAxis = Number.isFinite(baseVal) && baseVal > 0 && t.value < baseVal;
  const vramPct = safeRatioPct(t.vram, t.vramCeiling);
  const vramBreach = Number.isFinite(t.vramCeiling) && t.vramCeiling > 0 && t.vram > t.vramCeiling;
  const tickPct = 100; // ceiling tick at far right
  const deltaTxt = formatAxisDelta(t.value, t.baseline && t.baseline.value, breachAxis);
  return `<div class="gauges">
    <div class="gauge ${breachAxis ? 'breach' : 'ok'}" data-gauge="axis">
      <div class="gauge-h"><span class="gauge-k">${t.axis === 'tok_s' ? 'throughput' : esc(t.axis)}</span>
        <span class="tiny mono muted">baseline ≥ ${esc(t.baseline.value)} ${esc(t.baseline.unit)}</span></div>
      <div class="gauge-v mono">${esc(t.value)}<span class="unit">${esc(t.baseline.unit)}</span></div>
      <div class="spark-slot">${sparkline(t.history, t.baseline.value, true)}</div>
      <div class="gauge-sub"><span>${esc(t.baseline.model)}</span><span class="gauge-delta">${esc(deltaTxt)}</span></div>
    </div>
    <div class="gauge ${vramBreach ? 'breach' : 'ok'}" data-gauge="vram">
      <div class="gauge-h"><span class="gauge-k">VRAM</span><span class="tiny mono muted">ceiling ${esc(t.vramCeiling)} GB</span></div>
      <div class="gauge-v mono">${t.vram.toFixed(1)}<span class="unit">/ ${esc(t.vramCeiling)} GB</span></div>
      <div class="meter" role="meter" aria-label="VRAM usage in GB" aria-valuemin="0" aria-valuemax="${esc(t.vramCeiling)}" aria-valuenow="${t.vram.toFixed(1)}" style="margin-top:14px"><div class="meter-fill ${vramBreach ? 'breach' : ''}" style="width:${vramPct}%"></div><div class="meter-tick" data-label="ceil" style="left:${tickPct}%"></div></div>
      <div class="gauge-sub"><span class="gauge-temp">temp ${Math.round(t.temp)}°C</span><span class="gauge-power">${Math.round(t.power)} W</span></div>
    </div>
  </div>`;
}

/* ---------- targeted live-tick DOM patchers ---------- */
function patchCatalogStatus(r, inst) {
  const cardEl = $(`#catalog .card[data-id="${selEsc(r.id)}"]`);
  if (!cardEl) return false;
  const running = !!(inst && inst.state !== 'idle');
  if (cardEl.dataset) cardEl.dataset.running = String(running);
  const top = cardEl.querySelector && cardEl.querySelector('.card-top');
  if (!top) return false;
  const html = statusPill(inst);
  const existing = top.querySelector('.status-pill');
  if (!html) { if (existing && existing.remove) existing.remove(); return true; }
  const tmp = document.createElement('template');
  tmp.innerHTML = html.trim();
  const next = tmp.content.firstElementChild;
  if (next) {
    if (existing) existing.replaceWith(next);
    else top.appendChild(next);
  }
  return true;
}
function patchStepProgress(r, inst) {
  patchCatalogStatus(r, inst);
  if (STATE.selectedId !== r.id) return true;
  const listEl = $('#detail .steps');
  if (!listEl) return false;
  let patched = false;
  for (let i = 0; i < (inst.steps || []).length; i++) {
    const s = inst.steps[i];
    if (!s.progress || s.status !== 'active') continue;
    const stepEl = listEl.querySelector(`.step[data-step-idx="${i}"]`);
    if (!stepEl) return false;
    const meter = stepEl.querySelector('.step-progress .meter');
    const fill = stepEl.querySelector('.step-progress .meter-fill');
    const pctEl = stepEl.querySelector('.step-progress .step-pct');
    if (!meter || !fill || !pctEl) return false;
    const pct = Math.round((s._progress || 0) * 100);
    meter.setAttribute('aria-valuenow', String(pct));
    fill.style.width = `${pct}%`;
    pctEl.textContent = `${pct}%`;
    patched = true;
  }
  return patched;
}
function patchTelemetry(r, inst) {
  patchCatalogStatus(r, inst);
  if (STATE.selectedId !== r.id) return true;
  const t = inst && inst.telemetry;
  if (!t) return true;
  const axisEl = $('#detail [data-gauge="axis"]');
  const vramEl = $('#detail [data-gauge="vram"]');
  if (!axisEl || !vramEl) return false;
  const baseVal = Number(t.baseline && t.baseline.value);
  const breachAxis = Number.isFinite(baseVal) && baseVal > 0 && t.value < baseVal;
  axisEl.className = `gauge ${breachAxis ? 'breach' : 'ok'}`;
  const axisVal = axisEl.querySelector('.gauge-v');
  if (axisVal) axisVal.innerHTML = `${esc(t.value)}<span class="unit">${esc(t.baseline.unit)}</span>`;
  const sparkSlot = axisEl.querySelector('.spark-slot');
  if (sparkSlot) sparkSlot.innerHTML = sparkline(t.history, t.baseline.value, true);
  const deltaEl = axisEl.querySelector('.gauge-delta');
  if (deltaEl) deltaEl.textContent = formatAxisDelta(t.value, t.baseline && t.baseline.value, breachAxis);

  const vramPct = safeRatioPct(t.vram, t.vramCeiling);
  const vramBreach = Number.isFinite(t.vramCeiling) && t.vramCeiling > 0 && t.vram > t.vramCeiling;
  vramEl.className = `gauge ${vramBreach ? 'breach' : 'ok'}`;
  const vramVal = vramEl.querySelector('.gauge-v');
  if (vramVal) vramVal.innerHTML = `${t.vram.toFixed(1)}<span class="unit">/ ${esc(t.vramCeiling)} GB</span>`;
  const vramMeter = vramEl.querySelector('.meter');
  if (vramMeter) vramMeter.setAttribute('aria-valuenow', t.vram.toFixed(1));
  const vramFill = vramEl.querySelector('.meter-fill');
  if (vramFill) {
    vramFill.className = `meter-fill ${vramBreach ? 'breach' : ''}`;
    vramFill.style.width = `${vramPct}%`;
  }
  const tempEl = vramEl.querySelector('.gauge-temp');
  if (tempEl) tempEl.textContent = `temp ${Math.round(t.temp)}°C`;
  const powerEl = vramEl.querySelector('.gauge-power');
  if (powerEl) powerEl.textContent = `${Math.round(t.power)} W`;
  return true;
}

function stepsSectionHtml(inst) {
  if (!inst || !inst.steps.length) return '';
  return `<div class="section"><h3 class="section-h">${cap((inst.phase && BUSY.has(inst.state)) ? inst.state.replace(/-/g, ' ') : 'Progress')}</h3><div class="panel-box">${stepsList(inst)}</div></div>`;
}

function ledgerSectionHtml(r, inst, teardownActive) {
  return `<div class="section"><h3 class="section-h">${teardownActive ? cap(inst.state.replace(/-/g, ' ')) + ' — newest first' : 'Compensators — named undo + honest post-state'}</h3>
        <div class="panel-box">${inst ? ledgerRows(inst, teardownActive) : `<div class="ledger">${r.compensators.map(c => `<div class="comp-row"><div class="comp-top"><span class="comp-label">${esc(c.label)}</span>${c.human_gated ? '<span class="comp-gate">human-gated</span>' : ''}</div><div class="comp-cmd mono">$ ${esc(c.cmd)}</div><div class="comp-post">post-state: <b>${esc(c.postState)}</b></div></div>`).join('')}</div>`}</div></div>`;
}

function patchWorkflow(r, inst) {
  patchCatalogStatus(r, inst);
  if (STATE.selectedId !== r.id) return true;
  const detailRoot = $(`#detail .detail[data-recipe-id="${selEsc(r.id)}"]`);
  if (!detailRoot || !detailRoot.querySelector) return false;
  const statusSlot = detailRoot.querySelector('[data-slot="status"]');
  const stepsSlot = detailRoot.querySelector('[data-slot="steps"]');
  const andonSlot = detailRoot.querySelector('[data-slot="andon"]');
  const instSlot = detailRoot.querySelector('[data-slot="instrument"]');
  const ledgerSlot = detailRoot.querySelector('[data-slot="ledger"]');
  if (!statusSlot || !stepsSlot || !andonSlot || !instSlot || !ledgerSlot) return false;

  const activeBefore = typeof document !== 'undefined' ? document.activeElement : null;
  const focusDesc = captureFocusDescriptor(activeBefore);
  const teardownActive = !!(inst && (inst.state === 'tearing-down' || inst.state === 'rolling-back'));

  const setIfChanged = (el, html) => { if (el.innerHTML !== html) el.innerHTML = html; };
  setIfChanged(statusSlot, statusPill(inst));
  updateActionRow(r, inst);
  setIfChanged(stepsSlot, stepsSectionHtml(inst));
  setIfChanged(andonSlot, andonBanner(r, inst));
  setIfChanged(instSlot, instrument(r, inst));
  setIfChanged(ledgerSlot, ledgerSectionHtml(r, inst, teardownActive));

  if (!STATE.modal && activeBefore && activeBefore !== document.body && activeBefore.isConnected === false) {
    restoreFocusDescriptor(focusDesc);
  }
  return true;
}

/* ---------- steps ---------- */
function stepsList(inst) {
  if (!inst.steps.length) return '';
  return `<ul class="steps">${inst.steps.map((s, i) => {
    // determinate progress for a progress:true step that is active (or completed)
    const showBar = s.progress && (s.status === 'active' || (s.status === 'ok' && s._progress != null));
    const pct = Math.round((s._progress || 0) * 100);
    const bar = showBar ? `<div class="step-progress"><div class="meter" role="progressbar" aria-label="${esc(s.label)} progress" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${pct}"><div class="meter-fill" style="width:${pct}%"></div></div><span class="step-pct mono">${pct}%</span></div>` : '';
    return `<li class="step" data-step-idx="${i}" data-st="${esc(s.status)}">
    <span class="step-ico">${s.status === 'ok' ? ICON.check : s.status === 'fail' ? ICON.x : ''}</span>
    <span class="step-body"><div class="step-label">${esc(s.label)}</div><div class="step-cmd mono">${esc(s.cmd)}</div>${bar}</span>
  </li>`; }).join('')}</ul>`;
}

/* ---------- compensator ledger ---------- */
function ledgerRows(inst, teardown) {
  if (!inst.ledger.length) return `<div class="tiny muted">No destructive steps yet — nothing to undo.</div>`;
  const q = inst._teardownQueue;
  return `<div class="ledger">${inst.ledger.map((c, i) => {
    let running = '';
    if (teardown && q) {
      const idxInQ = q.findIndex(x => x.id === c.id);
      if (idxInQ < inst._teardownAt) running = 'done';
      else if (idxInQ === inst._teardownAt) running = 'active';
    }
    return `<div class="comp-row">
      <div class="comp-top"><span class="comp-label">${esc(c.label)}</span>${c.human_gated ? '<span class="comp-gate">human-gated</span>' : ''}
        ${running === 'active' ? '<span class="btn-spin spin" style="width:13px;height:13px;border-color:var(--cyan);border-right-color:transparent;margin-left:auto"></span>' : running === 'done' ? '<span style="margin-left:auto;color:var(--accent)">'+ICON.check+'</span>' : ''}</div>
      <div class="comp-cmd mono">$ ${esc(c.cmd)}</div>
      <div class="comp-post">post-state: <b>${esc(c.postState)}</b></div>
    </div>`;
  }).join('')}</div>`;
}

/* ---------- ANDON banner ---------- */
function andonBanner(r, inst) {
  if (!inst || !inst.andon) return '';
  const a = inst.andon;
  const canRollback = inst.ledger.length > 0;
  const dis = STATE.online ? '' : ' disabled';
  return `<div class="andon" role="alert" id="andon-focus" tabindex="-1">
    <div class="andon-top"><span class="andon-light"></span><span class="andon-title">${ICON.alert} Andon — line stopped</span></div>
    <div class="andon-contrast"><span class="exp">You expected ${esc(a.expected)} —</span> <span class="because">it halted because ${esc(a.because)}.</span>
      ${a.pin ? `<span class="pin mono">${esc(a.pin)}</span>` : ''}</div>
    <div class="andon-actions">
      <button class="btn btn-danger needs-exec" data-act="${esc(a.recovery.event)}" data-id="${esc(r.id)}"${dis}>${esc(a.recovery.label)}</button>
      ${canRollback ? `<button class="btn btn-ghost needs-exec" data-act="rollback" data-id="${esc(r.id)}"${dis}>Roll back ${inst.ledger.length} step${inst.ledger.length > 1 ? 's' : ''}</button>` : `<button class="btn btn-ghost" data-act="deselect">Dismiss</button>`}
    </div>
  </div>`;
}

/* ---------- config form ---------- */
function configForm(r) {
  const d = draftFor(r);
  const val = validateDraft(r);
  const errId = `action-err-${esc(r.id)}`;
  return `<div class="form-grid">${r.params.map(p => {
    const locked = p.locked;
    const id = `f-${esc(r.id)}-${esc(p.key)}`;
    const helpId = locked && p.help ? `tip-${esc(r.id)}-${esc(p.key)}` : '';
    const isInvalid = !val.ok && (val.field ? val.field === p.key : !locked);
    const errAttrs = isInvalid ? ` aria-invalid="true" aria-describedby="${errId}"` : '';
    let control;
    if (p.options) {
      control = `<select id="${id}" data-act="param" data-id="${esc(r.id)}" data-key="${esc(p.key)}" ${locked ? 'disabled' : ''}${errAttrs}>${p.options.map(o => `<option ${String(o) === String(d[p.key]) ? 'selected' : ''}>${esc(o)}</option>`).join('')}</select>`;
    } else {
      control = `<input id="${id}" value="${esc(d[p.key])}" data-act="param" data-id="${esc(r.id)}" data-key="${esc(p.key)}" ${locked ? 'readonly' : ''} ${typeof p.value === 'number' ? 'inputmode="numeric"' : ''}${errAttrs}>`;
    }
    const lockBtn = locked
      ? `<button type="button" class="lock has-tip" aria-label="${esc(p.label)} locked"${helpId ? ` aria-describedby="${helpId}"` : ''}>locked${p.help ? `<span class="tip" id="${helpId}" role="tooltip"><span class="tip-k">default-tier</span><br>${esc(p.help)}</span>` : ''}</button>`
      : '';
    return `<div class="field" data-locked="${locked}">
      <div class="field-head"><label for="${id}">${esc(p.label)}</label>${lockBtn}</div>
      ${control}
    </div>`;
  }).join('')}</div>`;
}

/* ---------- polymorphic "instrument" section per kind ---------- */
function instrument(r, inst) {
  // Unknown recipe_kind: no instrument exists for it. Say so plainly instead of
  // rendering an empty section (the actionRow already disables the run button).
  if (kindMeta(r).unsupported) {
    return `<div class="section"><h3 class="section-h">Instrument</h3>
      <div class="panel-box"><div class="tiny muted">No instrument for kind <span class="mono">${esc(r.kind || '?')}</span>. This Control Panel build measures launchable-server, batch-producer, modifier, and router-fleet recipes. Newer kinds need a panel update before they can be run or read here.</div></div></div>`;
  }
  if (!inst) return '';
  const measuring = ['measuring'].includes(inst.state);
  const terminal = ['ready', 'done', 'applied', 'stale'].includes(inst.state);

  if (r.kind === 'router-fleet' && inst.telemetry?.upstreams) {
    const ups = inst.telemetry.upstreams;
    return `<div class="section"><h3 class="section-h">Fleet — per-upstream health</h3>
      <div class="panel-box" tabindex="0" role="region" aria-label="Fleet — per-upstream health"><table class="fleet"><thead><tr><th scope="col">Upstream</th><th scope="col">Order</th><th scope="col">Required</th><th scope="col">Health</th></tr></thead>
      <tbody>${ups.map(u => `<tr><td>${esc(u.name)}</td><td class="order">${esc(u.order)}</td><td class="req">${u.required ? 'required' : 'optional'}</td>
        <td><span class="health-dot ${esc(u.health)}"></span><span class="mono tiny">${u.health === 'green' ? 'healthy' : u.health === 'amber' ? 'starting' : 'down'}</span></td></tr>`).join('')}</tbody></table>
      <div class="tiny muted mt12">Router stays <b>not-ready</b> until every required upstream is green. Teardown is refcounted — it stops the front only.</div></div></div>`;
  }
  if (r.kind === 'modifier' && inst.telemetry?.delta) {
    return `<div class="section"><h3 class="section-h">Measured delta vs unmodified ${esc(r.target)}</h3>
      <div class="delta-wrap">${inst.telemetry.delta.map(dd => {
        const pctNum = Number(dd.pct);
        const barW = Number.isFinite(pctNum) ? Math.min(100, Math.max(0, pctNum * 3)) : 0;
        return `<div class="delta-card"><div class="delta-res">@ ${esc(dd.at)}</div><div class="delta-val">+${esc(dd.pct)}%</div><div class="delta-bar"><span style="width:${barW}%"></span></div></div>`;
      }).join('')}</div>
      <div class="tiny muted mt12">No port, no server, no self-baseline — a modifier is judged purely by its delta against the base.</div></div>`;
  }
  if (r.kind === 'batch-producer' && (terminal || inst.telemetry?.bpw)) {
    const t = inst.telemetry || {};
    const bpwCeil = t.bpwCeil || 4.6;
    const bpwVal = t.bpw ?? r.baselines[0]?.value ?? 4.52;
    const bpwDisplay = t.bpw ?? r.baselines[0]?.value ?? '—';
    const bpwPct = safeRatioPct(bpwVal, bpwCeil);
    const wall = Math.round((inst.steps.reduce((a, s) => a + (s.dur || 0), 0)) / 1000 * 9.4);
    const written = inst.state === 'done';
    return `<div class="section"><h3 class="section-h">Producer output</h3>
      <div class="gauges" style="margin-bottom:14px">
        <div class="gauge ok"><div class="gauge-h"><span class="gauge-k">bits / weight</span><span class="tiny mono muted">target ≤ ${esc(bpwCeil)}</span></div><div class="gauge-v mono">${esc(bpwDisplay)}<span class="unit">bpw</span></div><div class="meter mt12" role="meter" aria-label="Bits per weight" aria-valuemin="0" aria-valuemax="${esc(bpwCeil)}" aria-valuenow="${esc(bpwVal)}"><div class="meter-fill" style="width:${bpwPct}%"></div><div class="meter-tick" data-label="ceil" style="left:100%"></div></div></div>
        <div class="gauge"><div class="gauge-h"><span class="gauge-k">build wall-clock</span></div><div class="gauge-v mono">${wall}<span class="unit">s</span></div><div class="gauge-sub mt12"><span>golden: ${esc(r.golden.kind)}</span><span>${written ? 'PASS' : '—'}</span></div></div>
      </div>
      <div class="outfile ${written ? 'written' : ''}">${written ? ICON.check : ICON.dash}<span class="mono">${esc(r.outputPath)}</span>${written ? `<span class="hash mono">${esc(inst.fileHash || '')}</span>` : '<span class="hash">not written yet</span>'}</div>
    </div>`;
  }
  if (r.kind === 'launchable-server' && inst.telemetry && (measuring || inst.state === 'ready')) {
    return `<div class="section"><h3 class="section-h">Live telemetry — instrument readout</h3>${serverGauges(r, inst)}
      <div class="tiny muted mt12">Green = inside the bound, red = breached. Axis vs baseline and VRAM vs ceiling shown as colour <b>and</b> number.</div></div>`;
  }
  return '';
}

/* ---------- action row (polymorphic primary action) ---------- */
function actionRow(r, inst) {
  const km = kindMeta(r);
  const st = inst ? inst.state : 'idle';
  const busy = BUSY.has(st);
  const offline = !STATE.online;
  const terminalGood = Object.hasOwn(TERMINAL_GOOD, r.kind) && st === TERMINAL_GOOD[r.kind];

  // A recipe_kind this build has no handler for: legible message, no dead button.
  const errId = `action-err-${esc(r.id)}`;
  if (km.unsupported) {
    return `<div class="action-row"><button class="btn" disabled>${esc(km.verb)}</button>
      <span id="${errId}" class="action-hint err" role="alert">${ICON.alert} Unsupported kind <span class="mono">${esc(r.kind || '?')}</span> — this Control Panel build has no plan for it. Update engine-room to run it.</span></div>`;
  }
  if (offline) {
    return `<div class="action-row"><button class="btn" disabled>${esc(km.verb)}</button>
      <span class="action-hint">${ICON.plug} Read-only — connect an executor to run. You can still browse, configure, and inspect.</span></div>`;
  }
  if (terminalGood || st === 'stale') {
    const driftBtn = (r.kind === 'launchable-server' && st === 'ready') ? `<button class="btn btn-ghost needs-exec" data-act="drift" data-id="${esc(r.id)}" title="simulate a driver bump">Simulate drift</button>` : '';
    const staleBtn = st === 'stale' ? `<button class="btn btn-warn needs-exec" data-act="reProbe" data-id="${esc(r.id)}">Re-probe (cheap)</button>` : '';
    return `<div class="action-row">
      ${staleBtn}
      <button class="btn btn-danger needs-exec" data-act="teardown" data-id="${esc(r.id)}">${esc(km.running)}</button>
      ${driftBtn}
      <span class="action-hint">${esc(stateHint(r, inst))}</span>
    </div>`;
  }
  if (busy) {
    return `<div class="action-row"><button class="btn btn-primary" disabled><span class="spin"></span>${esc(cap(st.replace(/-/g,' ')))}…</button>
      <span class="action-hint" aria-live="polite">${esc(inst.phase)}</span></div>`;
  }
  // idle or preflight-passed
  const pfOk = inst && inst.preflightOk;
  const val = validateDraft(r);
  const canRun = pfOk && val.ok;
  return `<div class="action-row">
    <button class="btn ${pfOk ? 'btn-ghost' : 'btn-cyan'} needs-exec" data-act="preflight" data-id="${esc(r.id)}">${pfOk ? 'Re-preflight' : 'Preflight'}</button>
    <button class="btn btn-primary needs-exec" data-act="run" data-id="${esc(r.id)}" ${canRun ? '' : 'disabled'}>${esc(km.verb)}${r.kind === 'modifier' ? ' to ' + esc(draftFor(r).target) : r.port ? ' :' + esc(draftFor(r).port) : ''}</button>
    <span id="${errId}" class="action-hint ${!val.ok ? 'err' : ''}"${!val.ok ? ' role="alert" aria-live="assertive"' : ''}>${!val.ok ? ICON.alert + ' ' + esc(val.why) : pfOk ? 'Preflight passed — clear to ' + esc(km.verb.toLowerCase()) + '.' : 'Run preflight to resolve the lock and probe artifacts before any long work.'}</span>
  </div>`;
}
// Surgically refresh ONLY the polymorphic action row (validity + run button +
// hint) and parameter field ARIA error links in place, so a free-text param
// input the user is mid-keystroke in is never destroyed — keeps focus + caret.
function syncConfigFieldAria(r) {
  if (typeof document === 'undefined' || !document.querySelectorAll) return;
  const val = validateDraft(r);
  const errId = `action-err-${r.id}`;
  const lockedByKey = Object.create(null);
  (r.params || []).forEach(p => { lockedByKey[p.key] = !!p.locked; });
  document.querySelectorAll(`#detail [data-act="param"][data-id="${selEsc(r.id)}"]`).forEach(el => {
    const key = el.dataset && el.dataset.key;
    const isInvalid = !val.ok && (val.field ? val.field === key : !lockedByKey[key]);
    if (isInvalid) {
      el.setAttribute('aria-invalid', 'true');
      el.setAttribute('aria-describedby', errId);
    } else {
      el.removeAttribute('aria-invalid');
      el.removeAttribute('aria-describedby');
    }
  });
}
function updateActionRow(r, inst) {
  const old = $('#detail .action-row');
  if (!old) return false;
  const tmp = document.createElement('template');
  tmp.innerHTML = actionRow(r, inst).trim();
  const next = tmp.content.firstElementChild;
  if (next) {
    old.replaceWith(next);
    syncConfigFieldAria(r);
    return true;
  }
  return false;
}
function stateHint(r, inst) {
  if (inst.state === 'ready') return r.kind === 'router-fleet' ? 'Router up — all required upstreams healthy.' : 'Serving on :' + r.port + ' (pid ' + inst.pid + ') — baseline passed.';
  if (inst.state === 'done') return 'Artifact written + golden passed.';
  if (inst.state === 'applied') return 'Overlay applied to ' + r.target + ' — delta measured.';
  if (inst.state === 'stale') return inst.phase;
  return '';
}
const cap = s => s.charAt(0).toUpperCase() + s.slice(1);

/* ---------- detail pane ---------- */
function renderDetail(animate) {
  const col = $('#detail');
  const r = recipeById(STATE.selectedId);
  if (!r) {
    col.innerHTML = `<div class="detail-empty">${ICON.reactor}<div style="font-weight:600;font-size:15px;color:var(--ink-dim)">Select a recipe</div><div class="tiny mt8">Pick an engine recipe from the catalog to see what it is, what it will do, and how to stand it up on your rig.</div></div>`;
    return;
  }
  const inst = Object.hasOwn(STATE.instances, r.id) ? STATE.instances[r.id] : null;
  const km = kindMeta(r);
  const contradiction = r.trust.verified && r.trust.resolvable === 'no';
  const teardownActive = inst && (inst.state === 'tearing-down' || inst.state === 'rolling-back');

  col.innerHTML = `<div class="detail ${animate ? 'anim' : ''}" data-recipe-id="${esc(r.id)}">
    <div class="detail-scroll">
      <button type="button" class="btn btn-ghost detail-back" data-act="back-to-catalog">Back to catalog</button>
      <div class="dh-top">
        <div style="flex:1">
          <div class="row"><span class="kind-tag" data-kind="${esc(r.kind)}">${esc(km.label)}</span> <span data-slot="status">${statusPill(inst)}</span></div>
          <h2 class="dh-title mt8">${esc(r.name)}</h2>
          <div class="dh-sub">${esc(r.blurb)}</div>
        </div>
      </div>
      <div class="dh-badges">${trustBadges(r, true)}</div>
      ${contradiction ? `<div class="lineage" style="background:var(--andon-dim);border-color:var(--andon);color:var(--ink)">${ICON.alert}<span>Verified <b>but won't resolve</b> — the claim is sound; the pinned artifact is gone. Re-resolve to use it.</span></div>` : ''}
      ${inst && inst.state === 'disconnected' ? `<div class="conn-lost" role="status">${ICON.plug}<span><b>Connection lost.</b> The executor disconnected while this was ${esc((inst._wasBusy || 'running').replace(/-/g,' '))}. The last reading is frozen — no gauges stream offline, and the run's outcome can't be confirmed. Reconnect the executor to start clean.</span></div>` : ''}
      ${inst && inst.lineage ? `<div class="lineage">${ICON.check}<span>${esc(inst.lineage.from)}</span><span class="arrow">→</span><span>${esc(inst.lineage.to)}</span></div>` : ''}

      <div class="section"><h3 class="section-h">What this will do</h3>
        <ul class="willdo">${r.willDo.map((w, i) => `<li><span class="n">${i + 1}</span><span>${esc(w)}</span></li>`).join('')}</ul></div>

      <div class="section"><h3 class="section-h">Baseline &amp; compatibility</h3>
        <div class="panel-box">
          ${r.baselines.length ? `<dl class="kv">${r.baselines.map(b => `<dt>${esc(b.model)}</dt><dd>${esc(b.value)} ${esc(b.unit)} <span class="muted">· ${esc(b.bound)}-bound${b.note ? ' ' + esc(b.note) : ''}</span></dd>`).join('')}</dl>` : `<div class="tiny muted">${r.kind === 'modifier' ? 'No self-baseline — measured purely as a delta vs the target.' : 'Readiness is upstream health, not a sampled axis.'}</div>`}
          <dl class="kv mt12"><dt>compat band</dt><dd>driver ${esc(r.compat.driver)} · cuda ${esc(r.compat.cuda)} · ${esc(r.compat.sm)}</dd>
          <dt>golden gate</dt><dd>${esc(r.golden.kind)} — <span class="muted">${esc(r.golden.desc)}</span></dd>
          ${r.conflictsWhen ? `<dt>conflicts</dt><dd style="color:var(--warn)">${esc(r.conflictsWhen)}</dd>` : ''}
          ${r.defectFloor ? `<dt>defect floor</dt><dd style="color:var(--warn)">${esc(r.defectFloor.dep)} ≥ ${esc(r.defectFloor.min)}</dd>` : ''}</dl>
        </div></div>

      <div class="section"><h3 class="section-h">Configure</h3>${configForm(r)}</div>

      ${actionRow(r, inst)}

      <div data-slot="steps">${stepsSectionHtml(inst)}</div>

      <div data-slot="andon">${andonBanner(r, inst)}</div>

      <div data-slot="instrument">${instrument(r, inst)}</div>

      <div data-slot="ledger">${ledgerSectionHtml(r, inst, teardownActive)}</div>

      <div class="section"><h3 class="section-h">Pinned artifacts</h3><div class="panel-box"><dl class="kv">${r.pins.map(p => `<dt>${esc(p.label)}</dt><dd>${esc(p.ref)} <span class="muted">${p.vendored ? '· vendored' : '· ⚠ not vendored'}</span></dd>`).join('')}</dl></div></div>
    </div>
  </div>`;
}

/* ---------- topbar / banner ---------- */
function renderChrome() {
  $('#app').dataset.online = STATE.online;
  document.documentElement.dataset.theme = STATE.theme;
  $('#theme-ico').innerHTML = STATE.theme === 'dark' ? ICON.sun : ICON.moon;
  const themeBtn = $('#theme-toggle') || $('[data-act="toggle-theme"]');
  if (themeBtn) {
    const isLight = STATE.theme === 'light';
    themeBtn.setAttribute('aria-pressed', String(isLight));
    themeBtn.setAttribute('aria-label', isLight ? 'Switch to dark theme' : 'Switch to light theme');
  }
  const ex = $('#exec'); ex.dataset.online = STATE.online;
  ex.setAttribute('aria-pressed', String(!!STATE.online));
  ex.querySelector('.exec-label').textContent = STATE.online ? 'Executor connected' : 'Offline — read-only';
  $('#readonly-banner').hidden = STATE.online;
  // filter chip states
  document.querySelectorAll('[data-filter-kind]').forEach(c => c.setAttribute('aria-pressed', STATE.filters.kind === c.dataset.filterKind));
  ['verified','resolvable','commercial'].forEach(k => { const c = $(`[data-filter-flag="${k}"]`); if (c) c.setAttribute('aria-pressed', STATE.filters[k]); });
}

/* ---------- modal ---------- */
function openModal(modal) {
  if (!modalOpener && typeof document !== 'undefined' && document.activeElement && document.activeElement !== document.body) {
    modalOpener = document.activeElement;
    modalOpenerDesc = captureFocusDescriptor(modalOpener);
  }
  STATE.modal = modal;
  renderModal();
}
function closeModal(callback) {
  const opener = modalOpener;
  const openerDesc = modalOpenerDesc;
  modalOpener = null;
  modalOpenerDesc = null;
  STATE.modal = null;
  renderModal();
  if (typeof callback === 'function') callback();
  if (!STATE.modal) {
    if (opener && typeof opener.focus === 'function' && opener.isConnected !== false) {
      try { opener.focus(); return; } catch (_) {}
    }
    if (restoreFocusDescriptor(openerDesc)) return;
    const fallback = $('#detail .action-row button') || $('#detail [data-act]') || $('#catalog .card[tabindex="0"]');
    if (fallback && typeof fallback.focus === 'function') {
      try { fallback.focus(); } catch (_) {}
    }
  }
}
function renderModal() {
  const host = $('#modal-host');
  if (!host) return;
  const m = STATE.modal;
  if (!m) {
    const existing = host.querySelector ? host.querySelector('dialog') : null;
    if (existing && typeof existing.close === 'function' && existing.open) {
      try { existing.close(); } catch (_) {}
    }
    host.innerHTML = '';
    return;
  }
  if (!modalOpener && typeof document !== 'undefined' && document.activeElement && document.activeElement !== document.body) {
    modalOpener = document.activeElement;
    modalOpenerDesc = captureFocusDescriptor(modalOpener);
  }
  let cls = 'modal';
  let inner = '';
  if (m.type === 'gate') {
    const c = m.comp;
    cls = 'modal modal-gate';
    inner = `<div class="modal-inner">
      <h2 class="modal-h" id="m-h"><span class="warn-ico">${ICON.alert}</span> Human gate required</h2>
      <p id="m-d" class="muted mt8" style="font-size:13.5px">This step can’t be scoped to engine-room alone. Approve the blast radius before it runs.</p>
      <div class="blast"><span class="blast-k">Blast radius</span>${esc(c.blastRadius)}</div>
      <div class="comp-row"><div class="comp-top"><span class="comp-label">${esc(c.label)}</span><span class="comp-gate">human-gated</span></div><div class="comp-cmd mono">$ ${esc(c.cmd)}</div><div class="comp-post">undo post-state: <b>${esc(c.postState)}</b></div></div>
      <div class="modal-actions"><button type="button" class="btn btn-ghost" data-act="gate-cancel">Cancel</button><button type="button" class="btn btn-warn" data-act="gate-approve" autofocus>Approve — I own this</button></div>
    </div>`;
  } else if (m.type === 'stop') {
    const r = recipeById(m.recipeId); const inst = Object.hasOwn(STATE.instances, m.recipeId) ? STATE.instances[m.recipeId] : null;
    cls = 'modal modal-danger';
    inner = `<div class="modal-inner">
      <h2 class="modal-h" id="m-h"><span class="danger-ico">${ICON.alert}</span> Stop ${esc(r.name)}?</h2>
      <p id="m-d" class="muted mt8" style="font-size:13.5px">Identity-verified so you don’t stop the wrong thing:</p>
      <div class="comp-row"><div class="comp-cmd mono">$ er stop --pid ${esc(inst.pid)} --port ${esc(r.port)}</div><div class="comp-post"><b>Stops engine-room’s server on :${esc(r.port)} (pid ${esc(inst.pid)})</b> — not any other ${esc(r.name.split(' ')[0])} you’re running.</div></div>
      <p class="tiny muted">Then compensators run newest-first: per-instance shim removed, PATH restored (your global PATH was never touched).</p>
      <div class="modal-actions"><button type="button" class="btn btn-ghost" data-act="stop-cancel">Keep running</button><button type="button" class="btn btn-danger" data-act="stop-confirm" autofocus>Stop &amp; tear down</button></div>
    </div>`;
  }
  host.innerHTML = `<dialog class="${cls}" role="alertdialog" aria-modal="true" aria-labelledby="m-h" aria-describedby="m-d" data-act="scrim">${inner}</dialog>`;
  const dlg = host.querySelector ? host.querySelector('dialog') : null;
  if (dlg) {
    if (typeof dlg.showModal === 'function') {
      try { if (!dlg.open) dlg.showModal(); } catch (_) { if (dlg.setAttribute) dlg.setAttribute('open', ''); }
    } else if (typeof dlg.setAttribute === 'function') {
      dlg.setAttribute('open', '');
    }
    if (typeof dlg.addEventListener === 'function') {
      dlg.addEventListener('cancel', (ev) => {
        ev.preventDefault();
        closeModal(STATE.modal && STATE.modal.onCancel);
      });
    }
    const f = dlg.querySelector ? dlg.querySelector('[autofocus]') : null;
    if (f && typeof f.focus === 'function') f.focus();
  }
}

/* ---------- toasts ---------- */
function toast(msg, kind) {
  const host = $('#toasts');
  if (!host) return;
  const el = document.createElement('div');
  el.className = 'toast' + (kind === 'warn' ? ' warn' : '');
  el.setAttribute('role', 'status');
  el.innerHTML = `<span class="tdot"></span><span>${esc(msg)}</span>`;
  host.appendChild(el);
  setTimeout(() => { el.style.opacity = '0'; el.style.transform = 'translateY(8px)'; setTimeout(() => el.remove(), 250); }, 3200);
}

/* ---------- master render ---------- */
function render() {
  const activeBefore = typeof document !== 'undefined' ? document.activeElement : null;
  const focusDesc = captureFocusDescriptor(activeBefore);
  if (STATE.modal && !modalOpener && activeBefore && activeBefore !== document.body) {
    modalOpener = activeBefore;
    modalOpenerDesc = focusDesc;
  }
  renderChrome();
  renderCatalog();
  renderDetail(false);
  renderModal();
  if (!STATE.modal && focusDesc && typeof document !== 'undefined'
      && (!document.activeElement || document.activeElement === document.body || document.activeElement.isConnected === false)) {
    restoreFocusDescriptor(focusDesc);
  }
}

/* ============================================================================
 * EVENT WIRING
 * ========================================================================== */
function selectRecipe(id) {
  STATE.selectedId = id;
  const main = $('#main');
  if (main) main.classList.add('detail-open');
  renderChrome(); renderCatalog(); renderDetail(true);
  const narrow = typeof window !== 'undefined' && typeof window.matchMedia === 'function'
    && window.matchMedia('(max-width: 760px)').matches;
  if (narrow) {
    const target = $('#detail .detail-back') || $('#detail [data-act]') || $('#main');
    if (target && typeof target.focus === 'function') target.focus();
  } else {
    const cardEl = $(`.card[data-id="${selEsc(id)}"]`);
    if (cardEl && typeof cardEl.focus === 'function') cardEl.focus();
  }
}

document.addEventListener('click', (e) => {
  const t = e.target && e.target.closest ? e.target.closest('[data-act]') : null;
  if (!t) return;
  const act = t.dataset.act, id = t.dataset.id, r = id ? recipeById(id) : null;
  switch (act) {
    case 'select': if (r) selectRecipe(id); break;
    case 'back-to-catalog': {
      const main = $('#main');
      if (main) main.classList.remove('detail-open');
      const cardEl = STATE.selectedId ? $(`.card[data-id="${selEsc(STATE.selectedId)}"]`) : $('#catalog .card');
      if (cardEl && typeof cardEl.focus === 'function') cardEl.focus();
      break;
    }
    case 'deselect': {
      const inst = Object.hasOwn(STATE.instances, STATE.selectedId) ? STATE.instances[STATE.selectedId] : null;
      if (inst) inst.andon = null;
      renderDetail(false);
      const nextFocus = $('#detail .action-row button:not(:disabled)')
        || $('#detail .action-row button')
        || $('#detail .detail-back')
        || $('#catalog .card[tabindex="0"]');
      if (nextFocus && typeof nextFocus.focus === 'function') nextFocus.focus();
      break;
    }
    case 'preflight': if (r) SIM.preflight(r); break;
    case 'run': if (r) SIM.run(r); break;
    case 'reResolve': if (r) SIM.reResolve(r); break;
    case 'fixFloor': if (r) SIM.fixFloor(r); break;
    case 'rollback': if (r) SIM.rollback(r); break;
    case 'teardown': if (r) SIM.beginTeardown(r); break;
    case 'drift': if (r) SIM.driftDetected(r); break;
    case 'reProbe': if (r) SIM.reProbe(r); break;
    case 'gate-approve': { const cb = STATE.modal && STATE.modal.onApprove; closeModal(cb); break; }
    case 'gate-cancel': { const cb = STATE.modal && STATE.modal.onCancel; closeModal(cb); break; }
    case 'stop-confirm': { const cb = STATE.modal && STATE.modal.onConfirm; closeModal(cb); break; }
    case 'stop-cancel': closeModal(); break;
    case 'scrim': if (e.target === t) { closeModal(STATE.modal && STATE.modal.onCancel); } break;
    case 'toggle-theme':
      STATE.theme = STATE.theme === 'dark' ? 'light' : 'dark';
      safeStorageSet('er-theme', STATE.theme);
      renderChrome();
      announce(`Switched to ${STATE.theme} theme.`);
      break;
    case 'toggle-exec':
      STATE.online = !STATE.online;
      // Going offline must HALT in-flight simulations (clear their timers/intervals)
      // so gauges stop streaming; going online clears the frozen 'disconnected' limbo.
      if (STATE.online) SIM.goOnline(); else SIM.goOffline();
      render();
      announce(STATE.online ? 'Executor connected — running enabled.' : 'Executor offline — read-only mode.');
      break;
    case 'filter-kind': STATE.filters.kind = STATE.filters.kind === t.dataset.filterKind ? null : t.dataset.filterKind; renderChrome(); renderCatalog(); announceFilterCount(); break;
    case 'filter-flag': STATE.filters[t.dataset.filterFlag] = !STATE.filters[t.dataset.filterFlag]; renderChrome(); renderCatalog(); announceFilterCount(); break;
    case 'clear-filters': {
      STATE.filters = { q: '', kind: null, verified: false, resolvable: false, commercial: false };
      const sb = $('#search');
      if (sb) sb.value = '';
      renderChrome(); renderCatalog(); announceFilterCount();
      const target = sb || $('#catalog .card[tabindex="0"]');
      if (target && typeof target.focus === 'function') target.focus();
      break;
    }
    case 'retry-catalog': loadCatalog(); break;
  }
});

// config inputs (changeParam)
document.addEventListener('input', (e) => {
  const t = e.target && e.target.closest ? e.target.closest('[data-act="param"]') : null; if (!t) return;
  const r = recipeById(t.dataset.id); if (!r) return;
  const d = draftFor(r);
  d[t.dataset.key] = t.value;
  // re-validate + re-enable run WITHOUT destroying the input the user is typing in:
  // surgically swap only the action row instead of rebuilding col.innerHTML.
  const inst = Object.hasOwn(STATE.instances, r.id) ? STATE.instances[r.id] : null;
  if (inst) inst.preflightOk = false;     // changing config invalidates preflight
  if (!updateActionRow(r, inst)) {
    // fallback: full re-render, then restore focus + caret like the SEARCH handler
    const key = t.dataset.key, selStart = t.selectionStart, selEnd = t.selectionEnd;
    renderDetail(false);
    const re = document.querySelector(`[data-act="param"][data-id="${selEsc(r.id)}"][data-key="${selEsc(key)}"]`);
    if (re) { re.focus(); try { re.setSelectionRange(selStart, selEnd); } catch (_) {} }
  }
});
document.addEventListener('input', (e) => {
  const s = e.target && e.target.closest ? e.target.closest('#search') : null; if (!s) return;
  STATE.filters.q = s.value; renderCatalog();
  announceFilterCount(250);
  // keep focus in the search box after re-render
  const ns = $('#search'); if (ns && ns !== s) { ns.focus(); ns.value = s.value; }
});

// keyboard: Esc closes modal or dismisses active tooltip without blurring; arrows move catalog selection
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape' && STATE.modal) { e.preventDefault(); closeModal(STATE.modal.onCancel); return; }
  if (e.key === 'Escape') {
    const tipHost = (e.target && e.target.closest && e.target.closest('.badge, .has-tip'))
      || (document.activeElement && document.activeElement.closest && document.activeElement.closest('.badge, .has-tip'));
    const hovered = document.querySelectorAll ? [...document.querySelectorAll('.badge:hover, .has-tip:hover')] : [];
    const targets = new Set(hovered);
    if (tipHost) targets.add(tipHost);
    if (targets.size) {
      targets.forEach(el => el.setAttribute('data-tip-dismissed', 'true'));
      e.preventDefault();
      return;
    }
  }
  if ((e.key === 'ArrowDown' || e.key === 'ArrowUp') && e.target.closest('#catalog')) {
    const list = filtered(); if (!list.length) return;
    e.preventDefault();
    let idx = list.findIndex(x => x.id === STATE.selectedId);
    idx = e.key === 'ArrowDown' ? Math.min(list.length - 1, idx + 1) : Math.max(0, idx - 1);
    selectRecipe(list[idx].id);
    requestAnimationFrame(() => $(`.card[data-id="${selEsc(list[idx].id)}"]`)?.focus());
  }
});
document.addEventListener('pointerout', (e) => {
  const tipHost = e.target && e.target.closest && e.target.closest('[data-tip-dismissed="true"]');
  if (tipHost && (!e.relatedTarget || !tipHost.contains(e.relatedTarget))) {
    tipHost.removeAttribute('data-tip-dismissed');
  }
});
document.addEventListener('focusout', (e) => {
  const tipHost = e.target && e.target.closest && e.target.closest('[data-tip-dismissed="true"]');
  if (tipHost && (!e.relatedTarget || !tipHost.contains(e.relatedTarget))) {
    tipHost.removeAttribute('data-tip-dismissed');
  }
});

/* ---------- catalog load (simulated GET /recipes) ---------- */
// Faithful stand-in for the real catalog GET: resolves with the recipe list, or
// REJECTS so the UI exercises its failure path. Replace with a real fetch().
// Forced-failure hooks (for the failure path + the test harness):
//   • ?catalogFail=1  in the URL
//   • window.__ER_FORCE_CATALOG_FAIL === true
function fetchCatalog() {
  return new Promise((resolve, reject) => {
    const forced = (typeof window !== 'undefined') &&
      (window.__ER_FORCE_CATALOG_FAIL === true ||
       (window.location && /[?&]catalogFail=1\b/.test(window.location.search || '')));
    setTimeout(() => {
      if (forced) reject(new Error('catalog GET failed (forced)'));
      else resolve(RECIPES);
    }, 650);
  });
}
function loadCatalog() {
  booting = true; catalogError = false;
  renderCatalog();              // shows skeletons while booting
  return fetchCatalog().then(() => {
    booting = false; catalogError = false; renderCatalog();
  }).catch(() => {
    booting = false; catalogError = true; renderCatalog();
    toast('Catalog failed to load — running read-only with no recipes.', 'warn');
  });
}

/* ---------- boot ---------- */
function hydrateStaticChrome() {
  const brandMark = document.getElementById('brand-mark');
  if (brandMark) brandMark.innerHTML = ICON.reactor.replace('fill="none"', 'fill="none" style="color:var(--accent)"');
  const searchIco = document.getElementById('search-ico');
  if (searchIco) searchIco.innerHTML = ICON.search;
  const themeIco = document.getElementById('theme-ico');
  if (themeIco) themeIco.innerHTML = ICON.moon;
  const rigGpu = document.getElementById('rig-gpu');
  if (rigGpu) rigGpu.textContent = RIG.gpu;
  const rigVram = document.getElementById('rig-vram');
  if (rigVram) rigVram.textContent = RIG.vramCeiling + ' GB';
  const rigDriver = document.getElementById('rig-driver');
  if (rigDriver) rigDriver.textContent = RIG.driver;
  const rigCuda = document.getElementById('rig-cuda');
  if (rigCuda) rigCuda.textContent = RIG.cuda + ' · ' + RIG.sm;
}
function boot() {
  hydrateStaticChrome();
  STATE.theme = safeStorageGet('er-theme', 'dark') || 'dark';
  renderChrome();
  renderDetail(false);
  loadCatalog();
}
if (typeof document !== 'undefined') {
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
}

# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/),
and this project adheres to [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

### Changed

### Fixed

## [1.0.6] - 2026-12-29

### Fixed
- Removed invalid `--extra dev` flag from `uv sync --locked` in `release.yml` verify job.

## [1.0.5] - 2026-12-29

### Fixed
- **Self-contained release verification job (`.github/workflows/release.yml`):** Inlined the full Python/JS/control-panel verification gate inside `release.yml` instead of calling `ci.yml` via `workflow_call` (which skipped downstream release jobs on tag push).

## [1.0.4] - 2026-12-29

### Fixed
- **WS08 Round-2 hardening, static typing & site accessibility (`#18`):** Hardened control-panel build/packaging, cleared `mypy` (`0` issues) and `ruff` checks across Python and JS/a11y suites (`139` Python + `20` JS tests), preserved stdlib-only runtime, and upgraded `@mcptoolshop/site-theme` to `2.4.3`.

## [1.0.3] - 2026-12-29

### Security
- Replaced shell-evaluated `run.cmd` launchers with `launch.json` + static `run.py` (`shell=False`) and control-character guards across launch paths and `_safe_extract_zip` (`#16`).
- Added strict slug allowlisting, canonical `realpath`/`commonpath` symlink teardown containment, and CIM `CreationDate` PID identity checks in `_exe_under` (`#16`).
- Split `release.yml` into read-only `build` -> `publish-npm` -> `release`, added `persist-credentials: false` across workflows, migrated Dependabot `pip -> uv` + `/site` security grouping, and cleared all `npm audit --audit-level=low` advisories (`#15`).

### Performance
- Eliminated N+1 SQLite queries via single-query `list_recipe_summaries` (`er list`) and batched `list_recipes` (`<= 6` queries) (`#16`).
- Parallelized rig detection (`ThreadPoolExecutor(3)`) with single-call `nvidia-smi -q -x` XML probing and fallback (`#16`).

### Accessibility & UI
- Completed full WCAG 2.2 AA remediation across `app/` Control Panel (in-place DOM patchers, single-tab-stop catalog, native `<dialog>` modals + focus restore, AA contrast tokens, `320px` reflow, `>= 24x24px` targets, reduced-motion safety, skip link/ARIA meters/`#sr-status`, fixed `$&` escaping in `app/build.mjs`) and Starlight `site/` (`@mcptoolshop/site-theme@^2.4.1`, light-mode cyan AA tokens, `logo.alt: ''`, mobile `<details>` dismissal), enforced by zero-dep `tests/test_a11y_static.mjs` (`#15`).

## [1.0.2] - 2026-12-08

### Security

- **OpenSSF Scorecard & Best Practices hardening:** Added weekly Scorecard workflow (`.github/workflows/scorecard.yml`), Dependabot configuration, SLSA build provenance attestation, keyless Cosign release signing, draft-first immutable GitHub Releases, and response SLAs in `SECURITY.md`, earning the OpenSSF Best Practices passing badge.
- **Supply-chain & CI pinning:** Pinned GitHub Actions to commit SHAs, added `uv.lock` and `package-lock.json` lockfiles, upgraded Node to 24 and npm dependency audits (`npm audit --audit-level=low`), and pinned `@dogfood-lab/atlas@1.28.0`.
- **Fuzzing & static analysis:** Added Python fuzz target and corpus tests (`fuzz/fuzz_engine_room.py`, `tests/test_fuzz_corpus.py`), JS `fast-check` property-based UI fuzz suite (`tests/test_ui_fuzz.js`), `ruff` linting, and `pytest -W error` CI checks; resolved 8 npm audit vulnerabilities in `site/`.

### Fixed

- **Release packaging & Cosign action pin:** Fixed `.github/workflows/release.yml` so `npm pack` runs inside `npm/` (`@mcptoolshop/engine-room`) instead of packing the private root `engine-room-dev` manifest, and pinned `sigstore/cosign-installer` to `v4.1.3` (`756fe2d`).

## [1.0.1] - 2026-10-14

### Fixed

- **The control panel's step ledger no longer calls a string replace that does nothing.** `app/ui.js` called `ICON.check.replace('24 24','24 24')`, which swaps a string for itself (CodeQL `js/identity-replacement`, two alerts: the source and the built page). The call is removed and `app/dist/control-panel.html` is rebuilt with `node app/build.mjs`; the page is unchanged.

## [1.0.0] - 2026-06-09

First public release of the `er` executor — the action half of the recipe-driven
provisioner for local AI engines.

### Added

- **Executor foundation (`er` CLI), stdlib-only.** Reads the verified recipe layer
  (`tensor-engine-knowledge/engines.db`, read-only), detects the live rig
  (`er rig` works with no recipe DB), and resolves a recipe against it — `rig` /
  `list` / `show` / `preflight`, all non-side-effecting. Recipe DB is located via
  `--db`, `$ER_RECIPES_DB`, or a relative default, with a clear error (not a stack
  trace) when missing.
- **Provision reconcile loop** (`provision` / `teardown` / `status`): resolve →
  lock → vendor → materialize → launch → measure. **Dry-run is the default** and
  prints the full plan — every side effect and its named compensator — before
  anything runs. The wired `--execute` path (gated behind `--execute` **and**
  `--model`) materializes the recipe's pinned artifacts into a per-instance
  directory under `ER_HOME` (never the global PATH), launches a local server bound
  to `127.0.0.1`, and measures it.
- **Ledger + compensators.** Every irreversible step is recorded on a ledger
  *before* it runs and carries a named, newest-first compensator, so a crashed run
  still has a rollback handle. Teardown is identity-verified — it only stops a PID
  that is alive *and* whose executable lives under our instance dir, so it never
  kills an unrelated process or a recycled PID.
- **Model + bound + VRAM measure gate.** The launched server is probed against the
  recipe's model-keyed baseline (bound-direction-aware) with an enforced VRAM
  ceiling; below baseline halts and rolls back.
- **Constraint evaluator** with a `(matcher, handler)` dispatch table and a `note`
  status — a constraint whose expression has no evaluator handler renders as
  `note` (with a footer count), legibly distinct from a deliberate `deferred`
  (re-checked at materialize) rather than silently passing.
- **97-test stdlib `unittest` suite** covering resolve, the backend providers, and
  the full provision path (download / materialize / launch / measure / teardown,
  including failure and rollback paths).
- **Control Panel prototype** (`app/`): a self-contained operator UI (mock data +
  timer-simulated side effects, faithful to the real JSON/WS API) to browse recipes
  and run them, with live telemetry, ANDON halts, and rollback. Built by a zero-dep
  builder into a single offline `dist/control-panel.html`, with a captured state
  gallery.
- **Operator docs:** README (with threat model), `executor/README.md`,
  `CONTRIBUTING.md` (the provider contract), and `design/data-contract.md` (the
  durable UI ↔ executor contract).

### Changed

- `er provision` is structured around a backend-agnostic orchestrator; the
  materialize / launch / probe bodies live in the `NativeWinCompile` provider.
  `preflight` shows a provider's real `match` result or `n/a — not implemented`
  for stubs, never a blank `YES` it cannot honor.

### Fixed

- The `conflicts_when cuda_toolkit>=13` gate now evaluates both the CUDA toolkit
  **and** the CUDA runtime and halts on an all-unknown CUDA state, instead of
  passing open on a live CUDA-13.x runtime when `nvcc` was absent.
- Teardown's identity-verified stop uses a tri-state CIM probe instead of the
  removed `wmic`, and the ledger only records `rolled-back` on a verified kill (or
  an already-gone process) — never a dishonest `rolled-back` over a live orphan.
- Downloads are atomic (`.part` + `os.replace` after a full sha256 verify, with a
  self-healing cache); launch raises an ANDON halt on a port already in use or a
  process that dies early (with a `server.log` tail), and the corrupt-ledger path
  degrades durably.

### Security

- `SECURITY.md` with the executor's trust boundary, the `--execute` side-effect
  surface, the "No secrets, no telemetry" statement, and supported-versions /
  private-advisory reporting. The README carries the matching threat-model section.
- The known Goal-1 gap is disclosed honestly: an unpinned artifact or placeholder
  sha is currently accepted without a content check, so the recipe DB and the
  artifact URLs it points at are trusted inputs until content-addressed vendoring
  lands.

[Unreleased]: https://github.com/mcp-tool-shop-org/engine-room/compare/v1.0.2...HEAD
[1.0.2]: https://github.com/mcp-tool-shop-org/engine-room/releases/tag/v1.0.2
[1.0.1]: https://github.com/mcp-tool-shop-org/engine-room/releases/tag/v1.0.1
[1.0.0]: https://github.com/mcp-tool-shop-org/engine-room/releases/tag/v1.0.0

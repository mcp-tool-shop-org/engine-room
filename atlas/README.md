# engine-room: how it works

Mapped at 2026-12-08 from commit 8563ffb by Atlas 1.28.0.

## What this is

9 parts, in Python (14 files), JavaScript (8 files), CSS (3 files), HTML (2 files), TypeScript (2 files) and Astro (1 file). Work enters through 6 doors; the busiest is CI, which reaches 4 parts. It publishes @mcptoolshop/engine-room to npm. It deploys a site to GitHub Pages. People run engine-room and er.

## What changed since 2026-12-05 (889584f)

- fuzz now imports executor.
- tests now imports fuzz.
- CI's push trigger now also names `app/**`, `fuzz/**`, `package-lock.json`, `package.json` and `uv.lock`.
- CI now also runs executor/cli.py, tests/test_ui_fuzz.js and verify.py.
- CI now also checks executor/ and fuzz/.
- And 1 more change to a door.
- app/data.js is now also read by tests/test_ui_fuzz.js.
- app/dist/control-panel.html is now read by tests/test_ui_fuzz.js.
- app/engine.js is now also read by tests/test_ui_fuzz.js.
- And 2 more new writers and readers of places.
- fuzz is a new part, drawn from `fuzz/**`.
- 8 files added and 16 changed content, across 6 parts.

## What comes in

1. **CI.** On a pull request; on a push touching 13 paths; or by hand. Runs executor/cli.py, tests/test_ui_fuzz.js, verify.py and 6 more; checks executor/ and fuzz/.
2. **Deploy site to GitHub Pages.** On a push to main touching 2 paths; or by hand. Runs site/astro.config.mjs and site/src/.
3. **Release.** When a tag matching `v*` is pushed; or by hand. Checks npm/bin/engine-room.mjs.
4. **OpenSSF Scorecard.** On a `branch_protection_rule` event; on a schedule (`29 16 * * 1`), Monday at 16:29 UTC; or by hand. Runs no file this map can see.
5. **engine-room** (a command people run). Runs npm/bin/engine-room.mjs.
6. **er** (a command people run). Runs executor/cli.py.

## What happens through CI

1. The workflow runs executor/cli.py in executor, verify.py in the repository root, and tests/test_ui_fuzz.js and tests/ in tests; it checks executor/ in executor and fuzz/ in fuzz.

## Who reads the results

CI writes nothing this map can see.

## The other doors

**Deploy site to GitHub Pages** runs site/astro.config.mjs and site/src/, and deploys the site.

**Release** checks npm/bin/engine-room.mjs and publishes @mcptoolshop/engine-room to npm, creates a GitHub release, and uploads dist/* to the release, on a tag push.

**OpenSSF Scorecard** runs no file this map can see and uploads a SARIF report to code scanning.

**engine-room** (a command people run) runs npm/bin/engine-room.mjs.

**er** (a command people run) runs executor/cli.py.

## What breaks what

- **executor** is imported by 2 parts (fuzz, the repository root), and by 1 more only from tests, is run as a child process by 1 part (the repository root), and sits on the path of 2 doors.
- **npm** is imported by no other part and sits on the path of 2 doors.
- **fuzz** is imported only from tests, by 1 part (tests), and sits on the path of 1 door.

## What tends to change together

No two source files changed together often enough to name.

Window: 180 days; a pair counts from 3 shared commits, since the window holds fewer than 30 qualifying commits.

## What no test touches

- **app** is imported by no test.
- **npm** is imported by no test.

## Written but never read

- **app/screenshots/*-catalog-dark.png** is written by app/screenshots/capture.mjs and read by nothing else in this repository.

## Helpers that look duplicated

No two parts export a helper that looks alike.

## Generated, never hand-edited

- **app/dist/control-panel.html** is written by app/build.mjs.
- **app/screenshots/*-catalog-dark.png** is written by app/screenshots/capture.mjs.

## Hand-authored

People write .github/, design/, the repository root and site/; 2 writes with paths built at run time may land here.

## Where to start

.github/workflows/ci.yml → executor/cli.py → executor/resolve.py → executor/recipes.py

Read those in order to follow one pull request end to end.

## What this map cannot see

- 1 import could not be resolved: `verify.py` imports a path built at run time.
- 2 writes use paths built at run time and are not named here.
- 13 writes and 5 reads go to a path their caller passes, not to this repository.
- 1 command is built at run time and not followed.
- Statistics confidence is low: fewer than 30 qualifying commits in the window, and fewer than 25 source files reach 10 revisions.

Regenerate with `npx --yes @dogfood-lab/atlas map`.

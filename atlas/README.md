# engine-room: how it works

Mapped at 2026-12-30 from commit 6e5d9ab by Atlas 1.28.0.

## What this is

9 parts, in Python (14 files), JavaScript (9 files), CSS (3 files), HTML (2 files), TypeScript (2 files) and Astro (1 file). Work enters through 6 doors; CI and Release each reach 7 parts, and CI is followed because a pull request goes through it. It publishes @mcptoolshop/engine-room to npm. It deploys a site to GitHub Pages. People run engine-room and er.

## What changed since 2026-12-29 (a339591)

- CI's push trigger now also names `npm/**`, `site/**` and `verify.py` and no longer names `site/astro.config.mjs`, `site/package-lock.json` and `site/package.json`.
- CI now also starts on a `workflow_call` event.
- CI now also runs app/build.mjs, site/astro.config.mjs and site/src/.
- And 3 more changes to doors.
- 1 file added and 33 changed content, across 8 parts.

## What comes in

1. **CI.** On a pull request; on a push touching 13 paths; on a `workflow_call` event; or by hand. Runs app/build.mjs, executor/cli.py, tests/test_a11y_static.mjs and 12 more; checks executor/, npm/bin/engine-room.mjs and fuzz/.
2. **Release.** When a tag matching `v*` is pushed; or by hand. Runs app/build.mjs, executor/cli.py, tests/test_a11y_static.mjs and 12 more; checks executor/, npm/bin/engine-room.mjs and fuzz/.
3. **Deploy site to GitHub Pages.** On a push to main touching 2 paths; or by hand. Runs site/astro.config.mjs and site/src/.
4. **OpenSSF Scorecard.** On a `branch_protection_rule` event; on a schedule (`29 16 * * 1`), Monday at 16:29 UTC; or by hand. Runs no file this map can see.
5. **engine-room** (a command people run). Runs npm/bin/engine-room.mjs.
6. **er** (a command people run). Runs executor/cli.py.

## What happens through CI

1. The workflow runs app/build.mjs in app, executor/cli.py in executor, verify.py in the repository root, site/astro.config.mjs and site/src/ in the site, and tests/test_a11y_static.mjs, tests/test_ui_fuzz.js and tests/ in tests; it checks executor/ in executor, fuzz/ in fuzz and npm/bin/engine-room.mjs in npm.
2. It writes to app/dist/control-panel.html.

## Who reads the results

- **app/dist/control-panel.html** is read by tests/test_ui_fuzz.js (from tests).

## The other doors

**Release** runs app/build.mjs, executor/cli.py, tests/test_a11y_static.mjs and 12 more, checks executor/, npm/bin/engine-room.mjs and fuzz/, writes to app/dist/control-panel.html and to npm/npm/dist, which is not tracked, and publishes @mcptoolshop/engine-room to npm, creates a GitHub release, and uploads dist/* and files named at run time to the release, on a tag push.

**Deploy site to GitHub Pages** runs site/astro.config.mjs and site/src/, and deploys the site.

**OpenSSF Scorecard** runs no file this map can see and uploads a SARIF report to code scanning.

**engine-room** (a command people run) runs npm/bin/engine-room.mjs.

**er** (a command people run) runs executor/cli.py.

## What breaks what

- **executor** is imported by 2 parts (fuzz, the repository root), and by 1 more only from tests, is run as a child process by 1 part (the repository root), and sits on the path of 3 doors.
- **npm** is imported by no other part and sits on the path of 3 doors.
- **the site** is imported by no other part and sits on the path of 3 doors.
- **fuzz** is imported only from tests, by 1 part (tests), and sits on the path of 2 doors.
- **app** is imported by no other part and sits on the path of 2 doors.
- **the repository root** is imported by no other part and sits on the path of 2 doors.
- **tests** is imported by no other part and sits on the path of 2 doors.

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
- 1 write goes to places this repository does not track, so it is not listed as generated.
- 24 writes and 5 reads go to a path their caller passes, not to this repository.
- 1 command is built at run time and not followed.
- Statistics confidence is low: fewer than 30 qualifying commits in the window, and fewer than 25 source files reach 10 revisions.

Regenerate with `npx --yes @dogfood-lab/atlas map`.

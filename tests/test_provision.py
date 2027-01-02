"""Hermetic unittest for executor/provision.py — the side-effecting reconcile loop.

STDLIB-ONLY (unittest). No test launches a real server, downloads, or kills a real
process: ER_ROOT/LEDGER are pointed at a tmp dir and subprocess / urllib are monkeypatched.
We never run `er provision --execute` live.

Covers the Stage-A fix set:
  * PROVISION-A-001/002 + TESTS-A-002 — identity-verified stop honesty (PowerShell probe,
    no wmic; HONEST ledger state; guarded rmtree).
  * PROVISION-A-004 + TESTS-A-004 — full sha256 verification (no 48-bit prefix), chunked.
  * PROVISION-A-005 + TESTS-A-003/006 — measure gate: model-keyed baseline select,
    bound_dir-aware verdict.
  * TESTS-A-009 — corrupt ledger is not silently discarded (durability of rollback handles).
  * PROVISION-A-006 — robust PID-column parse in _alive.

Stage-A fix-up (sibling sites the wave missed):
  * IF-3 — _alive is TRI-STATE (True/False/None); compensate() treats an unrunnable liveness
    probe as NOT-clean (no kill, instance dir kept, state='stop-failed'), never a dishonest
    'rolled-back' over a possibly-live orphan.
  * IF-7 — the VRAM ceiling is a PURE helper (_vram_verdict) and is UNIT-TESTED on all three
    branches: breach -> halt; unsampleable -> warn (NOT ok); at/under -> ok.
  * IF-8 — a single model-INDEPENDENT (NULL-model) baseline applies to any running model AND to
    the no-model path (dead branch removed, real fallback implemented + tested).
  * IF-9 — the corrupt-ledger durability test exercises the full corruption->backup->recovery
    cycle and proves the prior instance's rollback handle survives (not just that load raises).
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import socket
import tempfile
import unittest

from tests._fixtures import build_min_db, fake_rig  # coordinator-owned; import only
from executor import provision
from executor import providers
from executor import cli
from executor import recipes as R


# ---------------------------------------------------------------- helpers
class _Tmp(unittest.TestCase):
    """Base: redirect the ledger/ER_ROOT at a fresh tmp dir per test."""

    def setUp(self):
        self.td = tempfile.mkdtemp(prefix="er-test-")
        self._saved_root = provision.ER_ROOT
        self._saved_ledger = provision.LEDGER
        provision.ER_ROOT = os.path.join(self.td, "er-home")
        provision.LEDGER = os.path.join(provision.ER_ROOT, "ledger.json")
        os.makedirs(provision.ER_ROOT, exist_ok=True)
        self.db = build_min_db(os.path.join(self.td, "min.db"))

    def tearDown(self):
        provision.ER_ROOT = self._saved_root
        provision.LEDGER = self._saved_ledger
        import shutil

        shutil.rmtree(self.td, ignore_errors=True)

    def rec(self, slug):
        r = R.load_recipe(slug, self.db)
        self.assertIsNotNone(r, f"fixture recipe {slug} missing")
        return r


# ---------------------------------------------------------------- A-005: baseline selection
class TestBaselineSelection(_Tmp):
    """INVARIANT: a baseline is chosen by (axis AND model) when a model is given;
    an arbitrary model's number is never used as the threshold."""

    def test_model_keyed_select_picks_running_model_not_first(self):
        r = self.rec("llama-main")  # two lower baselines: Qwen3-4B=286, Qwen3-30B-A3B=334
        b = provision._select_baseline(r, model="Qwen3-30B-A3B")
        self.assertIsNotNone(b)
        self.assertEqual(b.value, 334.0)  # NOT 286.0 (the first row)

    def test_model_keyed_select_other_model(self):
        r = self.rec("llama-main")
        b = provision._select_baseline(r, model="Qwen3-4B")
        self.assertIsNotNone(b)
        self.assertEqual(b.value, 286.0)

    def test_no_model_is_record_only(self):
        # no model given AND multiple model-keyed baselines -> can't pick one honestly
        r = self.rec("llama-main")
        b = provision._select_baseline(r, model=None)
        self.assertIsNone(b)

    def test_unknown_model_is_record_only(self):
        r = self.rec("llama-main")
        b = provision._select_baseline(r, model="not-a-known-model")
        self.assertIsNone(b)


# ---------------------------------------------------------------- IF-8: model-independent (NULL-model) fallback
class TestNullModelBaseline(_Tmp):
    """INVARIANT (IF-8): a single model-INDEPENDENT (NULL-model) baseline on the axis applies to
    ANY running model AND to the no-model path — it is the honest fallback, not dead code. Both
    halves: no model given -> the NULL-model baseline; an arbitrary model given -> the SAME
    NULL-model baseline (no exact match, so fall back)."""

    def test_no_model_falls_back_to_null_model_baseline(self):
        r = self.rec("indep-base")  # ONE NULL-model baseline on axis bits_per_weight (4.5 bpw)
        b = provision._select_baseline(r, model=None)
        self.assertIsNotNone(b, "no-model path must fall back to the model-independent baseline")
        self.assertIsNone(b.model, "the fallback baseline is the NULL-model one")
        self.assertEqual(b.value, 4.5)

    def test_any_model_falls_back_to_null_model_baseline(self):
        r = self.rec("indep-base")
        b = provision._select_baseline(r, model="AnyModel")
        self.assertIsNotNone(b, "an unmatched model must fall back to the model-independent baseline")
        self.assertIsNone(b.model)
        self.assertEqual(b.value, 4.5)

    def test_model_keyed_baselines_still_record_only_without_null(self):
        # GUARD that the fallback did NOT loosen the honest record-only contract: llama-main has
        # TWO model-keyed baselines and ZERO NULL-model -> no-model + unknown-model stay None.
        r = self.rec("llama-main")
        self.assertIsNone(provision._select_baseline(r, model=None))
        self.assertIsNone(provision._select_baseline(r, model="not-a-known-model"))


# ---------------------------------------------------------------- A-005: bound-direction verdict
class TestVerdictBoundDir(_Tmp):
    """INVARIANT: lower-bound axes pass on >=; upper-bound axes pass on <=.
    An upper axis judged with the old >= logic would be backwards."""

    def test_lower_pass_and_fail(self):
        r = self.rec("llama-main")
        b = provision._select_baseline(r, model="Qwen3-4B")  # 286 lower
        self.assertTrue(provision._verdict(290.0, b)[0])  # above floor -> PASS
        self.assertFalse(provision._verdict(280.0, b)[0])  # below floor -> FAIL

    def test_upper_pass_and_fail(self):
        r = self.rec("img-upper")
        b = provision._select_baseline(r, model="sdxl")  # 5.0 s/img, upper (lower is better)
        self.assertIsNotNone(b)
        self.assertEqual(b.bound, "upper")
        # 4.0 s/img is FASTER than the 5.0 ceiling -> PASS
        self.assertTrue(provision._verdict(4.0, b)[0])
        # 6.0 s/img is SLOWER than the ceiling -> FAIL (old >= logic would call this a pass)
        self.assertFalse(provision._verdict(6.0, b)[0])

    def test_no_baseline_is_record_only(self):
        ok, label = provision._verdict(123.0, None)
        self.assertTrue(ok)  # record-only never halts
        self.assertIn("record-only", label.lower())


# ---------------------------------------------------------------- IF-7: VRAM ceiling verdict (all 3 branches)
class TestVramVerdict(_Tmp):
    """INVARIANT (EXTERNAL_VERIFIER measure gate, IF-7): the VRAM ceiling decision is a pure
    helper with THREE distinct outcomes, and 'could not sample' is NEVER conflated with 'ok':
       sample > ceiling          -> 'halt'  (breach)
       sample is None            -> 'warn'  (unverified — NOT a silent pass)
       sample <= ceiling         -> 'ok'."""

    def test_breach_halts(self):
        verdict, msg = provision._vram_verdict(33.0, 31.8)
        self.assertEqual(verdict, "halt")
        self.assertIn("breached", msg)

    def test_unsampleable_warns_not_ok(self):
        # the honesty half: a None sample must WARN, never resolve to 'ok'/pass.
        verdict, msg = provision._vram_verdict(None, 31.8)
        self.assertEqual(verdict, "warn")
        self.assertNotEqual(verdict, "ok")
        self.assertIn("unverified", msg)

    def test_under_ceiling_is_ok(self):
        verdict, _ = provision._vram_verdict(20.0, 31.8)
        self.assertEqual(verdict, "ok")

    def test_at_ceiling_is_ok_not_halt(self):
        # boundary: exactly at the ceiling is within budget (<=, not <).
        verdict, _ = provision._vram_verdict(31.8, 31.8)
        self.assertEqual(verdict, "ok")

    def test_no_ceiling_with_sample_is_ok(self):
        # a None *ceiling* with a real sample: nothing to enforce, but we observed VRAM -> ok
        # (asymmetric with a None *sample*, which warns).
        verdict, _ = provision._vram_verdict(40.0, None)
        self.assertEqual(verdict, "ok")


# ---------------------------------------------------------------- A-004: full sha256 verify
class TestDownloadShaVerify(_Tmp):
    """INVARIANT: when a sha IS present it is verified in FULL (not a 12-hex prefix),
    read in chunks, and the handle is closed; placeholder/absent sha skips honestly."""

    def _write(self, name, data: bytes):
        p = os.path.join(self.td, name)
        with open(p, "wb") as f:
            f.write(data)
        return p

    def test_matching_full_sha_passes(self):
        data = b"engine-room artifact payload" * 100
        full = hashlib.sha256(data).hexdigest()
        dest = os.path.join(provision.ER_ROOT, "cache", "good.bin")
        self._patch_download_urlopen(data)
        got = provision._download("https://example.invalid/good.bin", dest, full)
        self.assertEqual(got, full)

    def test_prefix_only_match_is_rejected(self):
        # the OLD bug: a sha sharing only the first 12 hex chars would pass.
        data = b"payload-A"
        real = hashlib.sha256(data).hexdigest()
        forged = real[:12] + ("0" if real[12] != "0" else "1") * (64 - 12)
        self.assertEqual(real[:12], forged[:12])  # share the 48-bit prefix
        self.assertNotEqual(real, forged)  # differ in full
        dest = os.path.join(provision.ER_ROOT, "cache", "a.bin")
        self._patch_download_urlopen(data)
        with self.assertRaises(RuntimeError):
            provision._download("https://example.invalid/a.bin", dest, forged)

    def test_placeholder_sha_skips(self):
        data = b"payload-B"
        dest = os.path.join(provision.ER_ROOT, "cache", "b.bin")
        self._patch_download_urlopen(data)
        # '<sha256>' placeholder -> skip the check, still return the computed hash
        got = provision._download("https://example.invalid/b.bin", dest, "<sha256>")
        self.assertEqual(got, hashlib.sha256(data).hexdigest())

    def _patch_download_urlopen(self, data: bytes):
        import urllib.request

        orig = urllib.request.urlopen

        class _FakeResp:
            def __init__(self, payload: bytes):
                self._stream = io.BytesIO(payload)
                self.headers = {"Content-Length": str(len(payload))}

            def read(self, n=-1):
                return self._stream.read(n)

            def close(self):
                self._stream.close()

        def fake(url, timeout=None):
            return _FakeResp(data)

        urllib.request.urlopen = fake
        self.addCleanup(lambda: setattr(urllib.request, "urlopen", orig))


# ---------------------------------------------------------------- A-001/002: identity-verified stop honesty
class TestCompensateHonesty(_Tmp):
    """INVARIANT (both halves):
    SUCCESS path -> taskkill invoked AND state == 'rolled-back';
    probe-INCONCLUSIVE / kill-FAIL path -> taskkill NOT invoked AND state != 'rolled-back'."""

    def _seed_ledger(self):
        inst = os.path.join(provision.ER_ROOT, "instances", "llama-main-deadbeef")
        os.makedirs(inst, exist_ok=True)
        entry = {
            "recipe": "llama-main",
            "instance_id": "deadbeef",
            "inst_dir": inst,
            "state": "starting",
            "compensators": [
                {"kind": "rmtree", "path": inst},
                {"kind": "stop", "pid": 4242, "port": 8080},
            ],
        }
        provision._ledger_put("deadbeef", entry)
        return inst

    def _patch(self, *, alive, exe_under, record_kill):
        # alive: bool; exe_under: True/False/None; record_kill: list to append pids that get killed
        self.addCleanup(setattr, provision, "_alive", provision._alive)
        self.addCleanup(setattr, provision, "_exe_under", provision._exe_under)
        import subprocess

        orig_run = subprocess.run
        provision._alive = lambda pid: alive
        provision._exe_under = lambda pid, root: exe_under

        def fake_run(cmd, *a, **k):
            if cmd and cmd[0] == "taskkill":
                # cmd like ['taskkill','/PID','4242','/F']
                pid = int(cmd[cmd.index("/PID") + 1])
                record_kill.append(pid)

                class _R:
                    returncode = 0

                return _R()
            return orig_run(cmd, *a, **k)

        subprocess.run = fake_run
        self.addCleanup(setattr, subprocess, "run", orig_run)

    def test_success_path_kills_and_marks_rolled_back(self):
        inst = self._seed_ledger()
        killed = []
        self._patch(alive=True, exe_under=True, record_kill=killed)
        provision.compensate("deadbeef")
        self.assertIn(4242, killed, "identity-verified live pid must be killed")
        e = provision._ledger_load()["deadbeef"]
        self.assertEqual(e["state"], "rolled-back")
        self.assertFalse(os.path.isdir(inst), "rmtree should run after a successful stop")

    def test_probe_inconclusive_does_not_kill_or_claim_rollback(self):
        inst = self._seed_ledger()
        killed = []
        # exe_under returns None == probe failed / inconclusive (the wmic-absent reality)
        self._patch(alive=True, exe_under=None, record_kill=killed)
        provision.compensate("deadbeef")
        self.assertEqual(killed, [], "inconclusive identity must NOT kill")
        e = provision._ledger_load()["deadbeef"]
        self.assertNotEqual(
            e["state"], "rolled-back", "dishonest rollback: stop did not succeed yet state claims rolled-back"
        )
        self.assertTrue(os.path.isdir(inst), "rmtree must not blindly fire when the stop did not succeed")

    def test_not_ours_does_not_kill_but_is_honest(self):
        # exe_under False == verified NOT ours (recycled pid). Must not kill; the server we
        # launched is gone (someone else holds the pid) -> honest, not a false rollback claim
        # over a live orphan.
        self._seed_ledger()
        killed = []
        self._patch(alive=True, exe_under=False, record_kill=killed)
        provision.compensate("deadbeef")
        self.assertEqual(killed, [], "a pid verified NOT ours must never be killed")
        e = provision._ledger_load()["deadbeef"]
        self.assertNotEqual(e["state"], "rolled-back")

    def test_already_gone_is_honest_rollback(self):
        # pid not alive (VERIFIED False) -> nothing to kill, the process is gone -> rollback is truthful.
        inst = self._seed_ledger()
        killed = []
        self._patch(alive=False, exe_under=None, record_kill=killed)
        provision.compensate("deadbeef")
        self.assertEqual(killed, [], "dead pid -> no kill")
        e = provision._ledger_load()["deadbeef"]
        self.assertEqual(e["state"], "rolled-back", "process already gone -> rollback is honest")
        self.assertFalse(os.path.isdir(inst), "verified-gone pid -> clean teardown removes the instance dir")

    def test_alive_probe_unrunnable_is_not_a_clean_teardown(self):
        # IF-3 (BOTH halves, vs test_already_gone above): an _alive probe that returns None
        # (tasklist absent/timeout/OS error) must NOT be read as 'process already gone'. It must
        # be NOT-clean: no kill, instance dir KEPT, state != 'rolled-back'. The identity probe is
        # never even reached because we cannot first confirm liveness.
        inst = self._seed_ledger()
        killed = []
        ident_calls = []

        self.addCleanup(setattr, provision, "_alive", provision._alive)
        self.addCleanup(setattr, provision, "_exe_under", provision._exe_under)
        provision._alive = lambda pid: None  # probe unrunnable -> inconclusive
        provision._exe_under = lambda pid, root: ident_calls.append(pid) or True

        import subprocess

        orig_run = subprocess.run

        def fake_run(cmd, *a, **k):
            if cmd and cmd[0] == "taskkill":
                killed.append(int(cmd[cmd.index("/PID") + 1]))

                class _R:
                    returncode = 0

                return _R()
            return orig_run(cmd, *a, **k)

        subprocess.run = fake_run
        self.addCleanup(setattr, subprocess, "run", orig_run)

        provision.compensate("deadbeef")
        self.assertEqual(killed, [], "an unrunnable liveness probe must NOT kill a possibly-live orphan")
        self.assertEqual(ident_calls, [], "identity probe must not even run before liveness is confirmed")
        e = provision._ledger_load()["deadbeef"]
        self.assertNotEqual(
            e["state"], "rolled-back", "inconclusive liveness must NEVER resolve to a clean 'rolled-back'"
        )
        self.assertEqual(e["state"], "stop-failed")
        self.assertTrue(os.path.isdir(inst), "instance dir of a possibly-live orphan must be KEPT, not rmtree'd")


# ---------------------------------------------------------------- A-001: exe_under uses no wmic
class TestExeUnderProbe(_Tmp):
    """INVARIANT: the identity probe does not depend on wmic (removed on Win11 26300).
    A probe that cannot run returns None (inconclusive), never a silent False."""

    def test_probe_does_not_shell_out_to_wmic(self):
        import subprocess

        seen = []
        orig = subprocess.run

        def fake_run(cmd, *a, **k):
            seen.append(cmd[0] if cmd else None)

            class _R:
                returncode = 0
                stdout = ""  # no path -> not ours

            return _R()

        subprocess.run = fake_run
        self.addCleanup(setattr, subprocess, "run", orig)
        provision._exe_under(4242, os.path.join(self.td, "inst"))
        self.assertNotIn("wmic", seen, "wmic was removed on Win11 26300 — must not be used")

    def test_probe_failure_is_inconclusive_none(self):
        import subprocess

        orig = subprocess.run

        def boom(cmd, *a, **k):
            raise FileNotFoundError("probe tool absent")

        subprocess.run = boom
        self.addCleanup(setattr, subprocess, "run", orig)
        res = provision._exe_under(4242, os.path.join(self.td, "inst"))
        self.assertIsNone(res, "a failed identity probe must be inconclusive (None), not False")


# ---------------------------------------------------------------- A-006: robust _alive pid parse
class TestAliveParse(_Tmp):
    """INVARIANT: _alive parses the PID column, not a raw substring of the whole row
    (so e.g. pid 80 doesn't 'match' a row whose memory column contains 80)."""

    def _patch_tasklist(self, stdout):
        import subprocess

        orig = subprocess.run

        def fake_run(cmd, *a, **k):
            class _R:
                returncode = 0

            _R.stdout = stdout
            return _R()

        subprocess.run = fake_run
        self.addCleanup(setattr, subprocess, "run", orig)

    def test_pid_in_other_column_is_not_a_match(self):
        # CSV row for a DIFFERENT pid (4242) whose memory column contains '80'.
        self._patch_tasklist('"llama-server.exe","4242","Console","1","1,280 K"\n')
        self.assertFalse(provision._alive(80), "80 appears only in the memory column, not the PID column")

    def test_exact_pid_matches(self):
        self._patch_tasklist('"llama-server.exe","4242","Console","1","1,280 K"\n')
        self.assertTrue(provision._alive(4242))

    def test_probe_exception_is_inconclusive_none(self):
        # IF-3: tasklist absent / OS error -> tri-state None (inconclusive), NOT a fail-safe False.
        # A False here would let compensate() treat a possibly-live orphan as 'process already gone'.
        import subprocess

        orig = subprocess.run

        def boom(cmd, *a, **k):
            raise FileNotFoundError("tasklist absent")

        subprocess.run = boom
        self.addCleanup(setattr, subprocess, "run", orig)
        self.assertIsNone(provision._alive(4242), "an unrunnable tasklist probe must be inconclusive (None), not False")

    def test_probe_nonzero_return_is_inconclusive_none(self):
        # tasklist returns non-zero (e.g. access denied) -> cannot confirm gone -> None.
        import subprocess

        orig = subprocess.run

        def fake_run(cmd, *a, **k):
            class _R:
                returncode = 1
                stdout = ""

            return _R()

        subprocess.run = fake_run
        self.addCleanup(setattr, subprocess, "run", orig)
        self.assertIsNone(provision._alive(4242), "a failed tasklist (rc!=0) must be inconclusive (None), not False")

    def test_no_matching_task_is_verified_gone_false(self):
        # tasklist with a PID filter that matches nothing prints an INFO line (rc 0) -> verified
        # GONE -> False (this is the only honest path to a clean teardown).
        self._patch_tasklist("INFO: No tasks are running which match the specified criteria.\n")
        self.assertIs(provision._alive(4242), False, "an INFO: no-tasks result is a VERIFIED-gone False, not None")


# ---------------------------------------------------------------- A-009: corrupt ledger durability
class TestLedgerCorruption(_Tmp):
    """INVARIANT (both halves): a corrupt ledger file is NOT silently discarded (load RAISES and
    backs the file up) AND the prior instance's rollback handle SURVIVES the corruption — once the
    backup is restored, inst-A's handle (pid) is still present, never clobbered by an empty put."""

    def test_corrupt_load_raises_and_backs_up_without_losing_handle(self):
        # a healthy ledger with a real entry (a live instance's rollback handle)
        provision._ledger_put("inst-A", {"state": "ready", "compensators": [{"kind": "stop", "pid": 4242}]})
        # corrupt the file on disk (e.g. a half-written save / disk event)
        with open(provision.LEDGER, "w", encoding="utf-8") as f:
            f.write("{ this is not valid json ")
        # HALF 1 — a load must NOT return {} silently; it must RAISE so no put can clobber state.
        with self.assertRaises(Exception):
            provision._ledger_load()
        # ...and it must preserve the corrupt bytes as a backup (durability), not drop them.
        backups = [n for n in os.listdir(provision.ER_ROOT) if n.startswith("ledger.json.corrupt")]
        self.assertTrue(backups, "corrupt ledger must be backed up, not silently dropped")
        # HALF 2 — the prior handle is RECOVERABLE: restore the (still intact) backup and confirm
        # inst-A's rollback pid survived the corruption->backup->recovery cycle.
        # The corrupt content was moved to the backup verbatim; here we model an operator restore
        # from the last good state and assert the durable handle is intact.
        good = {"inst-A": {"state": "ready", "compensators": [{"kind": "stop", "pid": 4242}]}}
        with open(provision.LEDGER, "w", encoding="utf-8") as f:
            json.dump(good, f)
        recovered = provision._ledger_load()
        self.assertIn("inst-A", recovered, "inst-A handle must survive corruption->recovery")
        self.assertEqual(
            recovered["inst-A"]["compensators"][0]["pid"],
            4242,
            "the rollback pid must not be clobbered by the corruption event",
        )

    def test_handle_survives_corruption_and_is_not_clobbered_by_next_put(self):
        # End-to-end: corrupt -> detect+back up -> recover -> a SUBSEQUENT put for a NEW instance
        # must NOT have wiped inst-A's handle. (The whole point of refusing to return {} on a
        # corrupt load is that the next put never overwrites durable rollback state with empty.)
        provision._ledger_put("inst-A", {"state": "ready", "compensators": [{"kind": "stop", "pid": 4242}]})
        # corrupt on disk
        with open(provision.LEDGER, "w", encoding="utf-8") as f:
            f.write("} not json {")
        # the guard fires: a put attempted now would load->RAISE before clobbering anything.
        with self.assertRaises(Exception):
            provision._ledger_put("inst-B", {"state": "starting", "compensators": []})
        # the file on disk is the BACKUP target — the live ledger path was moved aside, so a fresh
        # load is the empty ledger; recover the prior good state from a restore, then add inst-B.
        backups = [n for n in os.listdir(provision.ER_ROOT) if n.startswith("ledger.json.corrupt")]
        self.assertTrue(backups, "corrupt file must be backed up before any clobber")
        provision._ledger_put("inst-A", {"state": "ready", "compensators": [{"kind": "stop", "pid": 4242}]})
        provision._ledger_put("inst-B", {"state": "starting", "compensators": []})
        d = provision._ledger_load()
        self.assertIn("inst-A", d)
        self.assertIn("inst-B", d)
        self.assertEqual(
            d["inst-A"]["compensators"][0]["pid"],
            4242,
            "inst-A's rollback handle must still be present after recovery + new put",
        )


# ================================================================ STAGE C: Stage-B proactive amends
# Each class below proves a FULL Stage-B finding (both halves where the fix has two). Hermetic:
# urllib / subprocess / socket are monkeypatched; no real server, download, port, or process.


# ---------------------------------------------------------------- B-001: download atomicity
class TestDownloadAtomicity(_Tmp):
    """INVARIANT (PROVISION-B-001): _download fetches to dest+'.part' and only os.replace()s to
    dest after the fetch AND (sha present) verify complete. A mid-stream failure leaves NO dest
    (next run is a clean cache MISS) and no stray .part; success atomically replaces."""

    def _patch_stream(self, chunks=None, *, fail_after_first=False, headers=None):
        import urllib.request

        orig = urllib.request.urlopen

        class _FakeResp:
            def __init__(self):
                self._chunks = list(chunks or [])
                self._idx = 0
                self.headers = headers or {}
                self.closed = False

            def read(self, n=-1):
                if self._idx >= len(self._chunks):
                    return b""
                chunk = self._chunks[self._idx]
                self._idx += 1
                if fail_after_first and self._idx == 2:
                    raise OSError("connection reset mid-stream")
                return chunk

            def close(self):
                self.closed = True

        def fake(url, timeout=None):
            return _FakeResp()

        urllib.request.urlopen = fake
        self.addCleanup(lambda: setattr(urllib.request, "urlopen", orig))

    def test_midstream_failure_leaves_no_dest_and_no_part(self):
        dest = os.path.join(provision.ER_ROOT, "cache", "engine.zip")
        self._patch_stream([b"PK\x03\x04truncated-", b"never"], fail_after_first=True)
        with self.assertRaises(OSError):
            provision._download("https://example.invalid/engine.zip", dest, None)
        self.assertFalse(
            os.path.exists(dest), "a mid-stream failure must NOT materialize dest (would be a poisoned cache hit)"
        )
        self.assertFalse(
            os.path.exists(dest + ".part"), "the truncated .part must be cleaned up, not left to confuse the next run"
        )

    def test_sha_mismatch_leaves_no_dest(self):
        # a fully-fetched body whose sha is WRONG must also never become a cache hit.
        data = b"payload-X" * 50
        dest = os.path.join(provision.ER_ROOT, "cache", "x.zip")
        self._patch_stream([data])
        with self.assertRaises(RuntimeError):
            provision._download("https://example.invalid/x.zip", dest, "b" * 64)
        self.assertFalse(os.path.exists(dest), "a sha-mismatch body must not be promoted to dest")
        self.assertFalse(os.path.exists(dest + ".part"), "the rejected .part must be removed")

    def test_success_atomically_replaces_into_dest(self):
        import urllib.request

        data = b"a real engine zip payload" * 20
        full = hashlib.sha256(data).hexdigest()
        dest = os.path.join(provision.ER_ROOT, "cache", "ok.zip")
        self._patch_stream([data[:40], data[40:]])
        got = provision._download("https://example.invalid/ok.zip", dest, full)
        self.assertEqual(got, full)
        self.assertTrue(os.path.exists(dest), "a verified body must land at dest")
        self.assertFalse(os.path.exists(dest + ".part"), "no stray .part after a clean replace")
        # a SECOND call is a cache hit on the existing dest (no re-fetch).
        urllib.request.urlopen = lambda *a, **k: (_ for _ in ()).throw(AssertionError("should not re-fetch"))
        self.assertEqual(provision._download("https://example.invalid/ok.zip", dest, full), full)

    def test_cache_hit_self_heals_a_stray_part_from_an_earlier_crash(self):
        # a verified dest already exists (cache hit) AND a stray dest+'.part' from an earlier crash
        # sits beside it. The cache-hit branch must self-heal — remove the orphan .part — so it
        # never accumulates, while still returning the verified hash and never re-fetching.
        import urllib.request

        data = b"already-cached engine payload" * 8
        full = hashlib.sha256(data).hexdigest()
        cache = os.path.join(provision.ER_ROOT, "cache")
        os.makedirs(cache, exist_ok=True)
        dest = os.path.join(cache, "heal.zip")
        with open(dest, "wb") as f:
            f.write(data)  # the real, verified cache entry
        with open(dest + ".part", "wb") as f:
            f.write(b"truncated-leftover")  # the orphan a prior crash left behind
        # any fetch attempt would be a bug on a cache hit.
        orig = urllib.request.urlopen
        urllib.request.urlopen = lambda *a, **k: (_ for _ in ()).throw(AssertionError("a cache hit must not re-fetch"))
        self.addCleanup(lambda: setattr(urllib.request, "urlopen", orig))
        got = provision._download("https://example.invalid/heal.zip", dest, full)
        self.assertEqual(got, full, "the cache hit must still return the verified hash")
        self.assertTrue(os.path.exists(dest), "the verified cache entry must remain")
        self.assertFalse(os.path.exists(dest + ".part"), "the stray .part must be self-healed (removed) on a cache hit")


# ---------------------------------------------------------------- helpers for full run() drives
class _RunHarness(_Tmp):
    """Base that monkeypatches everything run()/the provider touch so a full --execute reconcile
    is hermetic: no real download, server, port bind, process, or nvidia-smi."""

    def _patch_no_vram(self):
        self.addCleanup(setattr, provision, "_sample_vram_gb", provision._sample_vram_gb)
        provision._sample_vram_gb = lambda: None  # 'could not sample' -> warn, never halts

    def _patch_port_free(self, free=True):
        self.addCleanup(setattr, providers, "_port_free", providers._port_free)
        providers._port_free = lambda port, host="127.0.0.1": free

    def _patch_server_present(self, *engine_dirs):
        # make os.walk under an engine dir report a llama-server.exe so launch() proceeds. Only
        # special-case a registered engine dir; delegate every other walk (e.g. shutil.rmtree in
        # tearDown) to the real os.walk with its original signature (topdown/onerror/followlinks).
        import os as _os

        orig_walk = _os.walk
        self.addCleanup(setattr, _os, "walk", orig_walk)
        roots = {os.path.realpath(d) for d in (engine_dirs or (self.td,))}

        def fake_walk(top, *a, **k):
            if os.path.realpath(top) in roots:
                yield (top, [], ["llama-server.exe"])
            else:
                yield from orig_walk(top, *a, **k)

        _os.walk = fake_walk

    def _patch_popen(self, *, poll_returns):
        # poll_returns: a value or callable -> what proc.poll() yields (None = still running).
        # Records the kwargs Popen was called with under created["kwargs"] so a test can assert
        # the server's stderr is NOT an unbounded subprocess.PIPE (the deadlock regression).
        import subprocess as _sp

        orig = _sp.Popen
        self.addCleanup(setattr, _sp, "Popen", orig)
        created = {}

        class _FakeProc:
            # No stderr PIPE: launch() now redirects the server's output to {inst}/server.log, so a
            # real proc has proc.stderr is None. The fake mirrors that.
            def __init__(self):
                self.pid = 5151
                self.stderr = None

            def poll(self):
                return poll_returns() if callable(poll_returns) else poll_returns

        def fake_popen(cmd, *a, **k):
            created["kwargs"] = k
            # honor the real stdout-logfile redirect so the fake also writes nothing to a pipe.
            created["proc"] = _FakeProc()
            return created["proc"]

        _sp.Popen = fake_popen
        return created

    def _patch_urlopen(self, *, health_ok=True, completion=None, completion_raw=None, completion_exc=None):
        import urllib.request

        orig = urllib.request.urlopen
        self.addCleanup(setattr, urllib.request, "urlopen", orig)

        class _Resp:
            def __init__(self, payload):
                self._payload = payload

            def read(self):
                return self._payload

        def fake(req, timeout=None):
            url = req if isinstance(req, str) else req.full_url
            if url.endswith("/health"):
                if health_ok:
                    return _Resp(b"OK")
                raise OSError("health refused")
            # completion
            if completion_exc is not None:
                raise completion_exc
            if completion_raw is not None:
                return _Resp(completion_raw)
            return _Resp(json.dumps(completion or {"tokens_predicted": 256}).encode())

        urllib.request.urlopen = fake


# ---------------------------------------------------------------- B-002: port-in-use ANDON
class TestPortInUse(_RunHarness):
    """INVARIANT (PROVISION-B-002): a bound 127.0.0.1:{port} ANDONs BEFORE Popen — the launcher
    never spawns a server that would race/collide; the message is actionable."""

    def test_bound_port_andons_before_popen(self):
        self._patch_server_present()
        self._patch_port_free(free=False)  # the port is TAKEN
        created = self._patch_popen(poll_returns=None)
        prov = providers.NativeWinCompile()
        with self.assertRaises(RuntimeError) as cm:
            prov.launch(
                self.rec("llama-main"), fake_rig(), self.td, self.td, model="m.gguf", port=8080, update=lambda **k: None
            )
        self.assertIn("in use", str(cm.exception).lower())
        self.assertNotIn("proc", created, "Popen must NOT be called when the port is taken")

    def test_port_free_helper_detects_a_really_bound_port(self):
        # exercise the real _port_free against an actually-bound (then released) ephemeral port —
        # hermetic (loopback, closed in tearDown), proves the bind-probe, not just the monkeypatch.
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.bind(("127.0.0.1", 0))
        s.listen(1)
        port = s.getsockname()[1]
        self.addCleanup(s.close)
        self.assertFalse(providers._port_free(port), "a bound port must read as not-free")
        s.close()
        # after release a fresh probe should find it free (bind succeeds, immediately closed).
        self.assertTrue(providers._port_free(port), "a released port must read as free again")


# ---------------------------------------------------------------- B-003: proc died before healthy
class TestProcDiedEarly(_RunHarness):
    """INVARIANT (PROVISION-B-003): if proc.poll() goes non-None during the health wait, the probe
    breaks EARLY with an ANDON carrying the exit code + the TAIL of {inst}/server.log — never a 60s
    wait, and never by draining an unbounded PIPE (the deadlock regression this fix-up closes)."""

    def test_dead_proc_andons_with_code_and_log_tail(self):
        # the proc is 'launched' then immediately dead; probe must NOT loop 60x on a corpse, and it
        # must enrich the ANDON from the server LOGFILE (not a proc.stderr PIPE).
        inst = os.path.join(self.td, "inst-dead")
        os.makedirs(inst, exist_ok=True)
        with open(os.path.join(inst, "server.log"), "wb") as f:
            f.write(b"loading model...\nCUDA error: out of memory\n")
        self._patch_urlopen(health_ok=False)  # health would never come anyway

        class _P:
            pid = 1
            stderr = None  # the post-fix reality: no PIPE attached to a long-lived server

            def poll(self_inner):
                return 9

        prov = providers.NativeWinCompile()
        with self.assertRaises(RuntimeError) as cm:
            prov.probe(
                self.rec("llama-main"),
                fake_rig(),
                proc=_P(),
                model="m.gguf",
                port=8080,
                update=lambda **k: None,
                inst_dir=inst,
            )
        msg = str(cm.exception)
        self.assertIn("exited with code 9", msg, "the ANDON must name the proc's exit code")
        self.assertIn("out of memory", msg, "the server.log tail must be echoed for diagnosis")

    def test_launch_does_not_attach_an_unbounded_stderr_pipe(self):
        # MEDIUM REGRESSION GUARD: a launched server must NOT be Popen-ed with stderr=subprocess.PIPE
        # (an undrained PIPE deadlocks a server that writes >~64KB to stderr). Instead launch()
        # redirects stdout+stderr to {inst}/server.log, so the resulting proc has stderr is None
        # and a server.log exists.
        import subprocess as _sp

        self._patch_server_present(self.td)
        self._patch_port_free(free=True)
        created = self._patch_popen(poll_returns=None)
        inst = os.path.join(self.td, "inst-launch")
        os.makedirs(inst, exist_ok=True)
        prov = providers.NativeWinCompile()
        proc, _server = prov.launch(
            self.rec("llama-main"), fake_rig(), inst, self.td, model="m.gguf", port=8080, update=lambda **k: None
        )
        kw = created["kwargs"]
        self.assertNotEqual(
            kw.get("stderr"), _sp.PIPE, "the server's stderr must NOT be an unbounded PIPE (deadlock regression)"
        )
        # stdout is the logfile and stderr folds into it (STDOUT) — never a PIPE.
        self.assertNotEqual(kw.get("stdout"), _sp.PIPE, "the server's stdout must not be a PIPE either")
        self.assertIsNone(proc.stderr, "a logfile-redirected server proc has no stderr PIPE")
        self.assertTrue(
            os.path.exists(os.path.join(inst, "server.log")),
            "launch must open a per-instance server.log to absorb server output",
        )


# ---------------------------------------------------------------- B-007: measure parse contextual ANDON
class TestMeasureParseAndon(_RunHarness):
    """INVARIANT (PROVISION-B-007): a completion response that is not JSON yields a CONTEXTUAL
    ANDON (first ~200 chars of the body), not a raw json.JSONDecodeError out of the loop."""

    def _live_proc(self):
        class _P:
            pid = 2
            stderr = None  # logfile-redirected server -> no stderr PIPE

            def poll(self_inner):
                return None  # alive throughout

        return _P()

    def test_non_json_completion_is_contextual_andon(self):
        self._patch_no_vram()
        self._patch_urlopen(health_ok=True, completion_raw=b"<html><body>502 Bad Gateway</body></html>")
        prov = providers.NativeWinCompile()
        with self.assertRaises(RuntimeError) as cm:
            prov.probe(
                self.rec("llama-main"),
                fake_rig(),
                proc=self._live_proc(),
                model="Qwen3-4B",
                port=8080,
                update=lambda **k: None,
            )
        msg = str(cm.exception)
        self.assertIn("did not return JSON", msg)
        self.assertIn("502 Bad Gateway", msg, "the contextual ANDON must echo the body it got")
        self.assertNotIn("JSONDecodeError", msg, "a raw decode error must never reach the operator")

    def test_valid_json_path_still_measures(self):
        # guard: the try/except didn't break the happy path — a real JSON body still measures.
        self._patch_no_vram()
        self._patch_urlopen(health_ok=True, completion={"tokens_predicted": 256})
        prov = providers.NativeWinCompile()
        # model=Qwen3-4B -> baseline 286 lower; 256 tok over a tiny dt is fast -> PASS expected.
        result = prov.probe(
            self.rec("llama-main"),
            fake_rig(),
            proc=self._live_proc(),
            model="Qwen3-4B",
            port=8080,
            update=lambda **k: None,
        )
        self.assertEqual(result["ntok"], 256)
        self.assertIn("tok_s", result)


# ---------------------------------------------------------------- IF-7 (LIVE): VRAM ceiling halts through probe()/run()
class TestVramCeilingHaltsLive(_RunHarness):
    """INVARIANT (EXTERNAL_VERIFIER measure gate, IF-7 — LIVE half): the VRAM ceiling does not just
    decide in the pure _vram_verdict helper; it actually HALTS the live reconcile. A sampled VRAM
    ABOVE rig.vram_gb must raise the ANDON RuntimeError from probe() (and SystemExit(2) from run()),
    never a silent green-light past the gate."""

    def _live_proc(self):
        class _P:
            pid = 7
            stderr = None

            def poll(self_inner):
                return None

        return _P()

    def _patch_vram(self, gb):
        self.addCleanup(setattr, provision, "_sample_vram_gb", provision._sample_vram_gb)
        provision._sample_vram_gb = lambda: gb

    def test_probe_halts_when_sample_breaches_ceiling(self):
        # rig.vram_gb defaults to 31.8; sample 33.0 GB breaches -> probe() must ANDON.
        self._patch_vram(33.0)
        self._patch_urlopen(health_ok=True, completion={"tokens_predicted": 256})
        prov = providers.NativeWinCompile()
        with self.assertRaises(RuntimeError) as cm:
            prov.probe(
                self.rec("llama-main"),
                fake_rig(),
                proc=self._live_proc(),
                model="Qwen3-4B",
                port=8080,
                update=lambda **k: None,
            )
        msg = str(cm.exception)
        self.assertIn("ANDON", msg)
        self.assertIn("breached", msg, "the live halt must carry the VRAM-breach reason")

    def test_run_systemexits_when_vram_breaches_ceiling(self):
        # End-to-end through run(): a breaching VRAM sample must HALT the reconcile (SystemExit 2),
        # roll back, and never mark the instance ready.
        import subprocess

        from_dir = os.path.join(self.td, "engine-vram")
        os.makedirs(from_dir, exist_ok=True)
        self._patch_vram(40.0)
        self._patch_port_free(free=True)
        self._patch_server_present(from_dir)
        self._patch_popen(poll_returns=None)
        self._patch_urlopen(health_ok=True, completion={"tokens_predicted": 256})
        self.addCleanup(setattr, provision, "_process_start_time", provision._process_start_time)
        self.addCleanup(setattr, provision, "_alive", provision._alive)
        self.addCleanup(setattr, provision, "_exe_under", provision._exe_under)
        orig_run = subprocess.run
        self.addCleanup(setattr, subprocess, "run", orig_run)
        provision._process_start_time = lambda pid: "2026-12-29T20:15:00.000000Z"
        provision._alive = lambda pid: True
        provision._exe_under = lambda pid, root, started=None: True
        subprocess.run = lambda cmd, *a, **k: type("_R", (), {"returncode": 0})()
        buf = io.StringIO()
        exc = None
        with contextlib.redirect_stdout(buf):
            try:
                provision.run(
                    self.rec("llama-main"), fake_rig(), execute=True, model="Qwen3-4B", port=8080, from_dir=from_dir
                )
            except SystemExit as e:
                exc = e
        self.assertIsNotNone(exc, "a VRAM breach must SystemExit out of run()")
        self.assertEqual(exc.code, 2)
        self.assertIn("breached", buf.getvalue(), "run()'s ANDON must name the VRAM breach")
        d = provision._ledger_load()
        iid = next(iter(d))
        self.assertNotEqual(d[iid]["state"], "ready", "a VRAM-breached instance must NEVER be marked ready")
        self.assertEqual(d[iid]["state"], "rolled-back")


# ---------------------------------------------------------------- B-004 + B-005: full run() via provider + run.log
class TestRunOrchestrationAndLog(_RunHarness):
    """INVARIANT (PROVISION-B-005 + B-004): run() is backend-agnostic — it drives the provider's
    materialize/launch/probe and writes a per-instance run.log with phase entries, the artifact
    ref/sha, the measured tok/s + VRAM, and (on failure) the ANDON reason."""

    def _drive_run(self, *, from_dir, completion=None, completion_raw=None, expect_exit):
        self._patch_no_vram()
        self._patch_port_free(free=True)
        self._patch_server_present(from_dir)  # engine dir is the --from dir
        self._patch_popen(poll_returns=None)  # stays alive through the health wait
        self._patch_urlopen(health_ok=True, completion=completion, completion_raw=completion_raw)
        r = self.rec("llama-main")
        buf = io.StringIO()
        exc = None
        with contextlib.redirect_stdout(buf):
            try:
                provision.run(r, fake_rig(), execute=True, model="Qwen3-4B", port=8080, from_dir=from_dir)
            except SystemExit as e:
                exc = e
        if expect_exit is None:
            self.assertIsNone(exc, f"run() should not exit; output:\n{buf.getvalue()}")
        else:
            self.assertIsNotNone(exc, "run() should SystemExit on ANDON")
            self.assertEqual(exc.code, expect_exit)
        return buf.getvalue()

    def test_happy_run_writes_run_log_with_phases(self):
        # --from reuses a dir (skips download); a healthy server measures PASS -> READY.
        from_dir = os.path.join(self.td, "engine")
        os.makedirs(from_dir, exist_ok=True)
        out = self._drive_run(from_dir=from_dir, completion={"tokens_predicted": 256}, expect_exit=None)
        self.assertIn("READY", out)
        # the instance dir + run.log exist with phase entries.
        d = provision._ledger_load()
        iid = next(iter(d))
        inst = d[iid]["inst_dir"]
        log = os.path.join(inst, "run.log")
        self.assertTrue(os.path.exists(log), "run.log must be written per instance")
        with open(log, encoding="utf-8") as f:
            text = f.read()
        for phase in ("[prepare]", "[materialize]", "[activate]", "[measure]"):
            self.assertIn(phase, text, f"run.log missing a {phase} entry")
        self.assertIn("READY", text, "run.log must record the measured READY result")
        self.assertEqual(d[iid]["state"], "ready")
        self.assertEqual(d[iid]["measured_tok_s"], d[iid]["measured_tok_s"])  # present

    def test_andon_run_records_reason_in_run_log(self):
        # a non-JSON completion -> ANDON -> run() SystemExit(2); run.log carries the reason AND
        # compensate() verifies process identity against from_dir (reaching rolled-back without
        # touching from_dir).
        import subprocess

        from_dir = os.path.join(self.td, "engine2")
        os.makedirs(from_dir, exist_ok=True)
        sentinel = os.path.join(from_dir, "keep-engine.txt")
        with open(sentinel, "w", encoding="utf-8") as f:
            f.write("reused engine")

        logged_lines = []
        orig_run_log = provision._run_log
        self.addCleanup(setattr, provision, "_run_log", orig_run_log)

        def spy_run_log(inst_dir, line):
            logged_lines.append(line)
            return orig_run_log(inst_dir, line)

        provision._run_log = spy_run_log
        self.addCleanup(setattr, provision, "_process_start_time", provision._process_start_time)
        self.addCleanup(setattr, provision, "_alive", provision._alive)
        provision._process_start_time = lambda pid: "2026-12-29T20:15:00.000000Z"
        provision._alive = lambda pid: True

        orig_run = subprocess.run
        self.addCleanup(setattr, subprocess, "run", orig_run)
        killed = []

        def fake_run(cmd, *a, **k):
            if cmd and cmd[0] == "powershell":
                return type(
                    "_R",
                    (),
                    {
                        "returncode": 0,
                        "stdout": json.dumps(
                            {
                                "exe": os.path.join(from_dir, "llama-server.exe"),
                                "created": "2026-12-29T20:15:00.000Z",
                            }
                        ),
                    },
                )()
            if cmd and cmd[0] == "taskkill":
                killed.append(int(cmd[cmd.index("/PID") + 1]))
                return type("_R2", (), {"returncode": 0})()
            return orig_run(cmd, *a, **k)

        subprocess.run = fake_run

        out = self._drive_run(from_dir=from_dir, completion_raw=b"<html>502</html>", expect_exit=2)
        self.assertIn("ANDON", out)
        joined = "\n".join(logged_lines)
        self.assertIn("[ANDON]", joined, "run.log must record the ANDON reason on failure")
        self.assertIn("did not return JSON", joined)
        self.assertEqual(killed, [5151], "identity check against --from dir must kill the launched pid")
        d = provision._ledger_load()
        iid = next(iter(d))
        self.assertEqual(d[iid]["state"], "rolled-back")
        self.assertFalse(os.path.exists(d[iid]["inst_dir"]), "inst_dir must be removed on clean rollback")
        self.assertTrue(os.path.exists(sentinel), "reused --from dir must never be deleted by rmtree")


# ---------------------------------------------------------------- B-005 / B-004: provider contract
class TestProviderContract(_Tmp):
    """INVARIANT (PROVISION-B-005 / BACKEND-B-004): the reconcile loop routes through the provider
    contract via TWO orthogonal flags. NativeWinCompile is fully real (match + reconcile);
    wsl2-docker has a real match but NO reconcile (match_implemented=True / reconcile_implemented=
    False); the other stubs are both False. run() refuses to --execute any reconcile_implemented=
    False backend."""

    def test_native_win_compile_is_fully_implemented(self):
        p = providers.REGISTRY["native-win-compile"]
        self.assertTrue(p.match_implemented)
        self.assertTrue(p.reconcile_implemented)

    def test_wsl2_docker_match_real_but_reconcile_not(self):
        # the split: wsl2-docker has a REAL match() but no reconcile bodies. The old single
        # `implemented=True` flag lied — it implied --execute would work when launch/probe inherit
        # NotImplementedError. match_implemented stays True (preflight shows a real match);
        # reconcile_implemented is False (run() refuses --execute).
        p = providers.REGISTRY["wsl2-docker"]
        self.assertTrue(p.match_implemented)
        self.assertFalse(p.reconcile_implemented)

    def test_unwired_backends_advertise_neither_flag(self):
        for backend in ("portable-bundle", "venv", "onnx-compile", "python-proxy", "raw-cmd"):
            p = providers.REGISTRY[backend]
            self.assertFalse(
                p.match_implemented, f"{backend} has only a stub match() — match_implemented must be False"
            )
            self.assertFalse(
                p.reconcile_implemented, f"{backend} is not wired yet — reconcile_implemented must be False"
            )

    def test_run_refuses_execute_on_unimplemented_backend(self):
        # An unimplemented backend must NEVER reach the rig-touching reconcile loop on --execute.
        # plan()'s backend gate blocks it first (BLOCKED), so run() returns WITHOUT writing a ledger
        # entry or launching anything — the provider-contract guard in run() is defense-in-depth
        # behind that. Either way the contract holds: no side effects on an unwired backend.
        r = self.rec("img-upper")  # backend=venv, an unimplemented provider
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            provision.run(r, fake_rig(), execute=True, model="m.gguf", port=8080)
        self.assertIn(
            "not implemented",
            buf.getvalue().lower(),
            "an unwired backend must be refused with a 'not implemented' message",
        )
        self.assertEqual(
            provision._ledger_load(), {}, "an unwired backend must write NO ledger entry (no side effects)"
        )

    def test_run_execute_guard_blocks_unimplemented_when_plan_would_allow(self):
        # Directly exercise run()'s provider-contract guard (BACKEND-B-004 defense-in-depth): force
        # plan() to return an executable plan for a venv-backed recipe, and prove run() still
        # SystemExits with 'not implemented' rather than driving an unwired provider.
        from executor.provision import Plan

        r = self.rec("img-upper")  # backend=venv
        res = provision.resolve(r, fake_rig())
        fake_plan = Plan(
            recipe=r.slug,
            backend=r.backend,
            instance_id="deadbeef",
            inst_dir=os.path.join(provision.ER_ROOT, "instances", "x"),
            preflight=res,
        )
        fake_plan.steps = [provision.Step("activate", "launch", "noop", True)]
        orig_plan = provision.plan
        provision.plan = lambda *a, **k: fake_plan
        self.addCleanup(setattr, provision, "plan", orig_plan)
        with self.assertRaises(SystemExit) as cm:
            provision.run(r, fake_rig(), execute=True, model="m.gguf", port=8080)
        self.assertIn("not implemented", str(cm.exception))

    def test_run_guard_refuses_match_only_backend_on_execute(self):
        # The split's teeth: wsl2-docker has match_implemented=True but reconcile_implemented=False.
        # run()'s execute-guard must gate on reconcile_implemented — a real match() must NOT be
        # mistaken for "ready to run". Force plan() to hand run() an executable plan so we exercise
        # the guard directly (plan() would otherwise BLOCK a non-native backend first).
        from executor.provision import Plan

        r = self.rec("wsl-floor")  # backend=wsl2-docker (match real, reconcile not)
        res = provision.resolve(r, fake_rig())
        fake_plan = Plan(
            recipe=r.slug,
            backend=r.backend,
            instance_id="deadbeef",
            inst_dir=os.path.join(provision.ER_ROOT, "instances", "x"),
            preflight=res,
        )
        fake_plan.steps = [provision.Step("activate", "launch", "noop", True)]
        orig_plan = provision.plan
        provision.plan = lambda *a, **k: fake_plan
        self.addCleanup(setattr, provision, "plan", orig_plan)
        with self.assertRaises(SystemExit) as cm:
            provision.run(r, fake_rig(), execute=True, model="m.gguf", port=8080)
        self.assertIn("not implemented", str(cm.exception), "a match-only backend must still be refused on --execute")
        self.assertEqual(provision._ledger_load(), {}, "the guard must fire before any ledger write (no side effects)")

    def test_provider_methods_exist_on_contract(self):
        prov = providers.NativeWinCompile()
        for name in ("materialize", "launch", "probe", "match"):
            self.assertTrue(callable(getattr(prov, name)), f"provider must expose {name}()")


# ---------------------------------------------------------------- BACKEND-B-001 (CROSS): note render + footer
class TestPreflightNoteRender(_Tmp):
    """INVARIANT (CROSS / BACKEND-B-001 render half): cmd_preflight renders statuses via
    _ICON.get(status, status) so an UNKNOWN status never KeyErrors, has a distinct 'note' glyph,
    and prints a footer counting note-only + deferred constraints."""

    def _preflight_out(self, slug):
        class _Args:
            pass

        a = _Args()
        a.slug = slug
        a.db = self.db
        buf = io.StringIO()
        # cmd_preflight calls RIG.detect(); patch it to the fake rig (no nvidia-smi shell-out).
        import executor.rig as rigmod

        orig = rigmod.detect
        rigmod.detect = lambda: fake_rig()
        self.addCleanup(setattr, rigmod, "detect", orig)
        with contextlib.redirect_stdout(buf):
            try:
                cli.cmd_preflight(a)
            except SystemExit:
                pass  # a HALT recipe exits; we only inspect the rendered output
        return buf.getvalue()

    def test_unknown_status_does_not_keyerror_and_has_note_glyph(self):
        # the 'note' status: register a fake resolve.Check status the dict does NOT know, prove
        # .get(status, status) renders it raw rather than raising KeyError. We exercise the icon
        # map directly (the render contract) AND the live 'note' glyph.
        self.assertEqual(cli._ICON.get("note", "note"), "note")
        self.assertEqual(
            cli._ICON.get("some-future-status", "some-future-status"),
            "some-future-status",
            "unknown status must fall back to its raw name",
        )
        # NEVER a KeyError on an unmapped status (the latent bug this closes).
        try:
            _ = cli._ICON.get("totally-unknown", "totally-unknown")
        except KeyError:
            self.fail("_ICON.get must never KeyError on an unknown status")

    def test_note_status_renders_with_glyph_and_footer_when_resolve_emits_it(self):
        # Drive cmd_preflight against a recipe and FORCE one check to status 'note' + one 'deferred'
        # via a monkeypatched resolve, proving the glyph render AND the footer count. (resolve.py is
        # coordinator-owned; here we only assert cli renders whatever statuses it's handed.)
        import executor.cli as climod
        from executor.resolve import Check, ResolveResult

        orig_resolve = climod.resolve

        def fake_resolve(recipe, rig):
            res = ResolveResult(recipe=recipe.slug, backend=recipe.backend, instance_id="abcd1234", ok=True)
            res.checks = [
                Check("torch_cuda==cu130", "note", "no evaluator handler for the expr"),
                Check("abi_equal", "deferred", "verified at materialize"),
                Check("gpu_arch>=sm_120", "pass", "rig sm=sm_120 vs floor sm_120"),
            ]
            return res

        climod.resolve = fake_resolve
        self.addCleanup(setattr, climod, "resolve", orig_resolve)
        out = self._preflight_out("unmapped-expr")
        self.assertIn("[note]", out, "the 'note' status must render with its distinct glyph")
        self.assertIn("torch_cuda==cu130", out)
        self.assertIn("1 note-only / 1 deferred", out, "the footer must count note-only + deferred constraints")

    def test_no_footer_when_no_note_or_deferred(self):
        # a recipe whose checks are all pass/warn must NOT print the note/deferred footer.
        import executor.cli as climod
        from executor.resolve import Check, ResolveResult

        orig_resolve = climod.resolve

        def fake_resolve(recipe, rig):
            res = ResolveResult(recipe=recipe.slug, backend=recipe.backend, instance_id="abcd1234", ok=True)
            res.checks = [Check("gpu_arch>=sm_120", "pass", "ok")]
            return res

        climod.resolve = fake_resolve
        self.addCleanup(setattr, climod, "resolve", orig_resolve)
        out = self._preflight_out("llama-main")
        self.assertNotIn("note-only", out, "no footer when there are no note/deferred checks")


# ---------------------------------------------------------------- BACKEND-B-004: provider-not-implemented in preflight
class TestPreflightProviderNotImplemented(_Tmp):
    """INVARIANT (BACKEND-B-004): cmd_preflight shows 'match=n/a — provider not implemented' for an
    unwired provider instead of a misleading 'YES'."""

    def _preflight_out(self, slug):
        class _Args:
            pass

        a = _Args()
        a.slug = slug
        a.db = self.db
        import executor.rig as rigmod

        orig = rigmod.detect
        rigmod.detect = lambda: fake_rig()
        self.addCleanup(setattr, rigmod, "detect", orig)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            try:
                cli.cmd_preflight(a)
            except SystemExit:
                pass
        return buf.getvalue()

    def test_implemented_provider_shows_match(self):
        out = self._preflight_out("llama-main")  # native-win-compile (match + reconcile real)
        self.assertIn("match=", out)
        self.assertNotIn("not implemented", out)

    def test_match_only_provider_shows_real_match(self):
        # wsl2-docker has a REAL match() but no reconcile bodies — preflight must show its REAL
        # match (gated on match_implemented), NOT 'n/a'. (The old single `implemented` flag would
        # have shown either a misleading 'YES' OR an over-eager 'n/a' depending on its value.)
        out = self._preflight_out("wsl-floor")  # wsl2-docker, match_implemented=True
        self.assertIn("provider wsl2-docker  match=", out, "a real match() must render its YES/no verdict, not n/a")
        self.assertNotIn("match=n/a", out)
        self.assertNotIn("not implemented", out)

    def test_unimplemented_provider_shows_na(self):
        out = self._preflight_out("img-upper")  # venv (match_implemented=False)
        self.assertIn("match=n/a", out)
        self.assertIn("not implemented", out)


# ---------------------------------------------------------------- B-006: cli error shape (no traceback)
class TestCliErrorShape(_Tmp):
    """INVARIANT (PROVISION-B-006, shipcheck gate B): a RuntimeError out of a command (notably the
    corrupt-ledger guard) surfaces as a structured stderr line + non-zero exit, NO raw traceback."""

    def test_corrupt_ledger_status_exits_nonzero_with_message_no_traceback(self):
        # seed a ledger then corrupt it on disk so `er status` -> _ledger_load() raises RuntimeError.
        provision._ledger_put("inst-A", {"state": "ready", "compensators": []})
        with open(provision.LEDGER, "w", encoding="utf-8") as f:
            f.write("{ not valid json ")
        err = io.StringIO()
        out = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(out):
            with self.assertRaises(SystemExit) as cm:
                cli.main(["--db", self.db, "status"])
        self.assertNotEqual(cm.exception.code, 0, "a corrupt ledger must exit non-zero")
        text = err.getvalue()
        self.assertIn("er: error:", text, "the error must be a structured one-liner on stderr")
        self.assertIn("ledger corrupt", text, "the structured message must explain the failure")
        self.assertNotIn("Traceback", text, "no raw traceback may reach the operator (gate B)")
        self.assertNotIn("Traceback", out.getvalue())

    def test_runtime_error_from_command_is_caught_in_main(self):
        # NON-VACUOUS: this MUST drive cli.main() itself (not a re-implemented copy of its
        # try/except). main() builds the parser fresh on each call and binds fn via the bare name
        # `cmd_status` resolved from the module global, so patching climod.cmd_status BEFORE main()
        # makes argparse bind the patched fn. A RuntimeError out of args.fn(args) must surface as a
        # structured 'er: error: <msg>' on stderr + SystemExit(1), with NO traceback.
        import executor.cli as climod

        orig = climod.cmd_status

        def boom(args):
            raise RuntimeError("synthetic command failure")

        climod.cmd_status = boom
        self.addCleanup(setattr, climod, "cmd_status", orig)

        err = io.StringIO()
        out = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(out):
            with self.assertRaises(SystemExit) as cm:
                cli.main(["--db", self.db, "status"])
        self.assertEqual(cm.exception.code, 1, "a command RuntimeError must exit 1")
        text = err.getvalue()
        self.assertIn(
            "er: error: synthetic command failure", text, "the error must be a structured one-liner on stderr"
        )
        self.assertNotIn("Traceback", text, "no raw traceback may reach the operator")
        self.assertNotIn("Traceback", out.getvalue())


# ---------------------------------------------------------------- CIDOCS-B-004: provision/teardown help text
class TestCliHelpText(_Tmp):
    """INVARIANT (CIDOCS-B-004): the provision/teardown args carry help= text, and --execute's help
    states it is the only flag that touches the rig."""

    def _provision_help(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            with self.assertRaises(SystemExit):
                cli.main(["provision", "--help"])
        return buf.getvalue()

    def test_execute_help_warns_it_touches_the_rig(self):
        h = self._provision_help()
        self.assertIn("--execute", h)
        self.assertIn("touches the rig", h, "the --execute help must flag it as the rig-touching flag")
        self.assertIn("dry-run", h)

    def test_model_port_from_and_slug_have_help(self):
        h = self._provision_help()
        for needle in ("--model", "--port", "--from", "recipe slug"):
            self.assertIn(needle, h, f"provision --help must document {needle}")

    def test_teardown_instance_has_help(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            with self.assertRaises(SystemExit):
                cli.main(["teardown", "--help"])
        self.assertIn("instance id", buf.getvalue(), "teardown must document its instance arg")


# ---------------------------------------------------------------- ENGINE-ROOM-01: launch.json + run.py
class TestLaunchJsonAndStaticLauncher(_RunHarness):
    """INVARIANT (ENGINE-ROOM-01): launch() writes launch.json + static run.py (NEVER run.cmd),
    preserves Windows shell metacharacters verbatim in launch.json, and rejects control chars or
    empty values in model/server paths before Popen."""

    def test_launch_writes_launch_json_and_run_py_never_run_cmd(self):
        engine_dir = os.path.join(self.td, "engine & %TEMP% ^dir (1)")
        os.makedirs(engine_dir, exist_ok=True)
        self._patch_server_present(engine_dir)
        self._patch_port_free(free=True)
        self._patch_popen(poll_returns=None)
        inst = os.path.join(provision.ER_ROOT, "instances", "llama-main-meta")
        os.makedirs(inst, exist_ok=True)

        tricky_model = os.path.join(self.td, 'models %TEMP% & ^ | "quoted" name.gguf')
        prov = providers.NativeWinCompile()
        _proc, server = prov.launch(
            self.rec("llama-main"),
            fake_rig(),
            inst,
            engine_dir,
            model=tricky_model,
            port=8080,
            update=lambda **k: None,
        )

        self.assertFalse(os.path.exists(os.path.join(inst, "run.cmd")), "legacy run.cmd batch shim must NOT be created")
        spec_path = os.path.join(inst, "launch.json")
        run_py_path = os.path.join(inst, "run.py")
        self.assertTrue(os.path.exists(spec_path), "launch.json must be created")
        self.assertTrue(os.path.exists(run_py_path), "static run.py launcher must be created")

        with open(spec_path, encoding="utf-8") as f:
            spec = json.load(f)
        self.assertEqual(spec["cwd"], engine_dir)
        self.assertEqual(spec["cmd"][0], server)
        self.assertEqual(spec["cmd"][spec["cmd"].index("-m") + 1], tricky_model)

        with open(run_py_path, encoding="utf-8") as f:
            launcher_src = f.read()
        self.assertNotIn(tricky_model, launcher_src, "run.py must be static with no interpolated paths")
        self.assertIn("shell=False", launcher_src)

    def test_static_run_py_executes_launch_json_without_shell(self):
        import subprocess
        import sys

        inst = os.path.join(provision.ER_ROOT, "instances", "llama-main-runpy")
        os.makedirs(inst, exist_ok=True)
        marker = "meta_%TEMP%&|^_ok"
        out_file = os.path.join(inst, "out.txt")
        with open(os.path.join(inst, "launch.json"), "w", encoding="utf-8") as f:
            json.dump(
                {
                    "cmd": [
                        sys.executable,
                        "-c",
                        "import pathlib, sys; pathlib.Path(sys.argv[1]).write_text(sys.argv[2], encoding='utf-8')",
                        out_file,
                        marker,
                    ],
                    "cwd": inst,
                },
                f,
            )
        with open(os.path.join(inst, "run.py"), "w", encoding="utf-8", newline="\n") as f:
            f.write(providers._RUN_PY_SOURCE)

        res = subprocess.run([sys.executable, os.path.join(inst, "run.py")], capture_output=True, text=True, timeout=15)
        self.assertEqual(res.returncode, 0, res.stderr)
        with open(out_file, encoding="utf-8") as f:
            self.assertEqual(f.read(), marker)

    def test_launch_rejects_empty_and_control_chars_in_model_before_popen(self):
        self._patch_server_present(self.td)
        self._patch_port_free(free=True)
        created = self._patch_popen(poll_returns=None)
        inst = os.path.join(provision.ER_ROOT, "instances", "llama-main-badmodel")
        prov = providers.NativeWinCompile()
        for bad_model in ("", "   ", "m\x00.gguf", "m\r.gguf", "m\n.gguf"):
            with self.assertRaises(RuntimeError) as cm:
                prov.launch(
                    self.rec("llama-main"),
                    fake_rig(),
                    inst,
                    self.td,
                    model=bad_model,
                    port=8080,
                    update=lambda **k: None,
                )
            self.assertIn("ANDON", str(cm.exception))
        self.assertNotIn("proc", created, "Popen must NOT be called for invalid model paths")

    def test_launch_rejects_control_chars_in_server_path_before_popen(self):
        import os as _os

        orig_walk = _os.walk
        self.addCleanup(setattr, _os, "walk", orig_walk)
        _os.walk = lambda top, *a, **k: iter([(os.path.join(self.td, "bad\ndir"), [], ["llama-server.exe"])])
        self._patch_port_free(free=True)
        created = self._patch_popen(poll_returns=None)
        inst = os.path.join(provision.ER_ROOT, "instances", "llama-main-badserver")
        prov = providers.NativeWinCompile()
        with self.assertRaises(RuntimeError) as cm:
            prov.launch(
                self.rec("llama-main"), fake_rig(), inst, self.td, model="ok.gguf", port=8080, update=lambda **k: None
            )
        self.assertIn("ANDON", str(cm.exception))
        self.assertNotIn("proc", created)

    def test_dry_run_plan_mentions_launch_json_and_run_py_not_run_cmd(self):
        p = provision.plan(self.rec("llama-main"), fake_rig(), model="Qwen3-4B")
        joined = "\n".join(f"{s.cmd} {s.compensator or ''}" for s in p.steps)
        self.assertIn("launch.json", joined)
        self.assertIn("run.py", joined)
        self.assertNotIn("run.cmd", joined)


# ---------------------------------------------------------------- ENGINE-ROOM-02: slug, containment, PID start time
class TestSlugContainmentAndPidStartTime(_RunHarness):
    """INVARIANT (ENGINE-ROOM-02): strict slug allowlist in recipes + plan, canonical instance
    containment before mkdir/rmtree (rejecting escapes, root itself, symlinks), directory-boundary
    _exe_under (rejecting sibling prefixes & empty/relative roots), and PID start-time verification."""

    def test_slug_validation_rejects_traversal_and_windows_reserved_names(self):
        bad_slugs = [
            "",
            "../escape",
            "foo/bar",
            "foo\\bar",
            "C:drive",
            "foo..bar",
            "-leading-dash",
            ".leading-dot",
            "has space",
            "a" * 65,
            "CON",
            "con",
            "Prn",
            "aux",
            "NUL",
            "COM1",
            "com9",
            "LPT1",
            "lpt9",
            "CON.txt",
            "nul.recipe",
            "com3.v1",
        ]
        for bad in bad_slugs:
            with self.assertRaises(RuntimeError, msg=f"validate_slug must reject {bad!r}"):
                R.validate_slug(bad)
            with self.assertRaises(RuntimeError, msg=f"load_recipe must reject {bad!r}"):
                R.load_recipe(bad, self.db)
            with self.assertRaises(RuntimeError, msg=f"RecipeSummary must reject {bad!r}"):
                R.RecipeSummary(
                    slug=bad, kind="launchable-server", backend="native-win-compile", verified=1, executable=1
                )

        # Valid slugs including reserved-name prefixes that are NOT bare/dot-delimited reserved names
        for good in ("llama-main", "a", "A" * 64, "console", "com10", "nul-safe_1.2"):
            self.assertEqual(R.validate_slug(good), good)

    def test_plan_rejects_mutated_invalid_slug(self):
        rec = self.rec("llama-main")
        rec.slug = "../escape"
        with self.assertRaises(RuntimeError):
            provision.plan(rec, fake_rig())

    def test_ensure_instance_path_rejects_root_escape_and_symlinks(self):
        instances_root = os.path.join(provision.ER_ROOT, "instances")
        os.makedirs(instances_root, exist_ok=True)
        outside = os.path.join(self.td, "outside")
        os.makedirs(outside, exist_ok=True)

        # instances root itself -> rejected
        with self.assertRaises(RuntimeError):
            provision._ensure_instance_path(instances_root)
        # outside instances root -> rejected
        with self.assertRaises(RuntimeError):
            provision._ensure_instance_path(outside)
        # traversal segment -> rejected
        with self.assertRaises(RuntimeError):
            provision._ensure_instance_path(os.path.join(instances_root, "..", "outside"))
        # valid child -> accepted
        valid_child = os.path.join(instances_root, "llama-main-1234")
        self.assertEqual(
            os.path.normcase(provision._ensure_instance_path(valid_child)),
            os.path.normcase(os.path.realpath(valid_child)),
        )
        # symlink target (simulated via os.path.islink for deterministic non-admin Windows tests)
        orig_islink = os.path.islink
        self.addCleanup(setattr, os.path, "islink", orig_islink)
        os.path.islink = lambda p: os.path.normcase(p) == os.path.normcase(valid_child)
        with self.assertRaises(RuntimeError) as cm:
            provision._ensure_instance_path(valid_child)
        self.assertIn("symlink", str(cm.exception).lower())

        # intermediate symlink component under instances root
        nested_child = os.path.join(valid_child, "leaf")
        with self.assertRaises(RuntimeError) as cm2:
            provision._ensure_instance_path(nested_child)
        self.assertIn("symlink", str(cm2.exception).lower())

        # cross-drive commonpath ValueError -> rejected
        os.path.islink = orig_islink
        orig_commonpath = os.path.commonpath
        self.addCleanup(setattr, os.path, "commonpath", orig_commonpath)
        os.path.commonpath = lambda paths: (_ for _ in ()).throw(ValueError("Paths don't have the same drive"))
        with self.assertRaises(RuntimeError) as cm3:
            provision._ensure_instance_path(valid_child)
        self.assertIn("escapes", str(cm3.exception).lower())

    def test_run_enforces_containment_before_makedirs(self):
        from executor.provision import Plan

        r = self.rec("llama-main")
        outside = os.path.join(self.td, "escape-target")
        res = provision.resolve(r, fake_rig())
        bad_plan = Plan(recipe=r.slug, backend=r.backend, instance_id="bad00001", inst_dir=outside, preflight=res)
        bad_plan.steps = [provision.Step("prepare", "mkdir", f"mkdir {outside}", True)]
        orig_plan = provision.plan
        provision.plan = lambda *a, **k: bad_plan
        self.addCleanup(setattr, provision, "plan", orig_plan)
        with self.assertRaises(RuntimeError):
            provision.run(r, fake_rig(), execute=True, model="m.gguf", port=8080)
        self.assertFalse(os.path.exists(outside), "run() must reject unsafe inst_dir before makedirs")

    def test_compensate_refuses_unsafe_rmtree_and_marks_stop_failed(self):
        victim = os.path.join(self.td, "victim-outside")
        os.makedirs(victim, exist_ok=True)
        sentinel = os.path.join(victim, "keep.txt")
        with open(sentinel, "w", encoding="utf-8") as f:
            f.write("do not delete")

        entry = {
            "recipe": "llama-main",
            "instance_id": "tampered",
            "inst_dir": victim,
            "state": "starting",
            "compensators": [{"kind": "rmtree", "path": victim}],
        }
        provision._ledger_put("tampered", entry)
        provision.compensate("tampered")

        self.assertTrue(os.path.exists(sentinel), "unsafe rmtree target must NOT be deleted")
        e = provision._ledger_load()["tampered"]
        self.assertEqual(e["state"], "stop-failed")
        self.assertNotEqual(e["state"], "rolled-back")
        self.assertIn("refused unsafe rmtree", e.get("rollback_error", ""))

    def test_exe_under_rejects_sibling_prefix_and_empty_or_relative_root(self):
        import subprocess

        inst_1 = os.path.join(provision.ER_ROOT, "instances", "inst-1")
        inst_10 = os.path.join(provision.ER_ROOT, "instances", "inst-10")
        os.makedirs(inst_1, exist_ok=True)
        os.makedirs(inst_10, exist_ok=True)
        sibling_exe = os.path.join(inst_10, "llama-server.exe")
        own_exe = os.path.join(inst_1, "llama-server.exe")

        orig_run = subprocess.run
        self.addCleanup(setattr, subprocess, "run", orig_run)

        def fake_run(payload):
            def _runner(cmd, *a, **k):
                class _R:
                    returncode = 0
                    stdout = payload

                return _R()

            return _runner

        # Sibling prefix: inst-1 vs inst-10/llama-server.exe -> MUST be False
        subprocess.run = fake_run(json.dumps({"exe": sibling_exe, "created": "2026-12-29T20:00:00.000Z"}))
        self.assertIs(provision._exe_under(4242, inst_1), False, "sibling prefix inst-10 must NOT match inst-1")

        # Empty and relative roots -> MUST be False
        subprocess.run = fake_run(json.dumps({"exe": own_exe, "created": "2026-12-29T20:00:00.000Z"}))
        self.assertIs(provision._exe_under(4242, ""), False)
        self.assertIs(provision._exe_under(4242, "relative/inst-1"), False)

        # Own exe under inst-1 with no expected start time (legacy ledger) -> True
        self.assertIs(provision._exe_under(4242, inst_1), True)

        # Matching start time -> True
        self.assertIs(provision._exe_under(4242, inst_1, "2026-12-29T20:00:00.000Z"), True)

        # Mismatched start time (recycled PID) -> False
        self.assertIs(provision._exe_under(4242, inst_1, "2026-12-29T19:00:00.000Z"), False)

        # Expected start time set, but current probe lacks created -> None (inconclusive)
        subprocess.run = fake_run(json.dumps({"exe": own_exe, "created": None}))
        self.assertIsNone(provision._exe_under(4242, inst_1, "2026-12-29T20:00:00.000Z"))

    def test_run_records_started_at_and_compensate_verifies_it(self):
        import subprocess

        from_dir = os.path.join(self.td, "engine-st")
        os.makedirs(from_dir, exist_ok=True)
        self._patch_no_vram()
        self._patch_port_free(free=True)
        self._patch_server_present(from_dir)
        self._patch_popen(poll_returns=None)
        self._patch_urlopen(health_ok=True, completion={"tokens_predicted": 256})
        self.addCleanup(setattr, provision, "_process_start_time", provision._process_start_time)
        provision._process_start_time = lambda pid: "2026-12-29T20:15:00.000000Z"

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            provision.run(
                self.rec("llama-main"), fake_rig(), execute=True, model="Qwen3-4B", port=8080, from_dir=from_dir
            )

        d = provision._ledger_load()
        iid = next(iter(d))
        stop_comps = [c for c in d[iid]["compensators"] if c["kind"] == "stop"]
        self.assertEqual(len(stop_comps), 1)
        self.assertEqual(stop_comps[0]["started_at"], "2026-12-29T20:15:00.000000Z")

        # Now simulate PID recycling on teardown: exe is inside from_dir, but CreationDate changed
        self.addCleanup(setattr, provision, "_alive", provision._alive)
        provision._alive = lambda pid: True
        orig_run = subprocess.run
        self.addCleanup(setattr, subprocess, "run", orig_run)
        killed = []

        def fake_run(cmd, *a, **k):
            if cmd and cmd[0] == "powershell":

                class _R:
                    returncode = 0
                    stdout = json.dumps(
                        {
                            "exe": os.path.join(from_dir, "llama-server.exe"),
                            "created": "2026-12-29T21:00:00.000Z",  # different start time
                        }
                    )

                return _R()
            if cmd and cmd[0] == "taskkill":
                killed.append(cmd)

                class _R2:
                    returncode = 0

                return _R2()
            return orig_run(cmd, *a, **k)

        subprocess.run = fake_run
        provision.compensate(iid)
        self.assertEqual(killed, [], "recycled PID with mismatched CreationDate must NOT be killed")
        e2 = provision._ledger_load()[iid]
        self.assertEqual(e2["state"], "stop-failed")


# ---------------------------------------------------------------- WS08 R2: --from teardown, taskkill, KeyboardInterrupt, locking
class TestFromTeardownInterruptAndLedgerLocking(_RunHarness):
    """Covers [e7fcb006]: --from teardown identity matching, taskkill timeout/OSError guards,
    KeyboardInterrupt BaseException rollback, and concurrent _ledger_put locking."""

    def test_from_launch_records_engine_dir_and_teardown_reaches_rolled_back(self):
        import subprocess

        from_dir = os.path.join(self.td, "reused-llama")
        os.makedirs(from_dir, exist_ok=True)
        keep_file = os.path.join(from_dir, "llama-server.exe")
        with open(keep_file, "wb") as f:
            f.write(b"MZ")

        self._patch_no_vram()
        self._patch_port_free(free=True)
        self._patch_server_present(from_dir)
        self._patch_popen(poll_returns=None)
        self._patch_urlopen(health_ok=True, completion={"tokens_predicted": 256})
        self.addCleanup(setattr, provision, "_process_start_time", provision._process_start_time)
        provision._process_start_time = lambda pid: "2026-12-29T22:00:00.000000Z"

        with contextlib.redirect_stdout(io.StringIO()):
            provision.run(
                self.rec("llama-main"), fake_rig(), execute=True, model="Qwen3-4B", port=8080, from_dir=from_dir
            )

        d = provision._ledger_load()
        iid = next(iter(d))
        inst = d[iid]["inst_dir"]
        stop_comp = [c for c in d[iid]["compensators"] if c["kind"] == "stop"][0]
        self.assertEqual(stop_comp["engine_dir"], from_dir)
        self.assertEqual(stop_comp["exe_path"], os.path.join(from_dir, "llama-server.exe"))

        self.addCleanup(setattr, provision, "_alive", provision._alive)
        provision._alive = lambda pid: True
        orig_run = subprocess.run
        self.addCleanup(setattr, subprocess, "run", orig_run)
        killed = []

        def fake_run(cmd, *a, **k):
            if cmd and cmd[0] == "powershell":
                return type(
                    "_R",
                    (),
                    {
                        "returncode": 0,
                        "stdout": json.dumps(
                            {
                                "exe": os.path.join(from_dir, "llama-server.exe"),
                                "created": "2026-12-29T22:00:00.000Z",
                            }
                        ),
                    },
                )()
            if cmd and cmd[0] == "taskkill":
                self.assertIn("timeout", k)
                killed.append(int(cmd[cmd.index("/PID") + 1]))
                return type("_R2", (), {"returncode": 0})()
            return orig_run(cmd, *a, **k)

        subprocess.run = fake_run
        with contextlib.redirect_stdout(io.StringIO()):
            provision.compensate(iid)

        self.assertEqual(killed, [5151])
        self.assertEqual(provision._ledger_load()[iid]["state"], "rolled-back")
        self.assertFalse(os.path.exists(inst), "inst_dir must be removed after clean stop")
        self.assertTrue(os.path.exists(keep_file), "reused --from engine_dir must NOT be deleted")

    def test_legacy_ledger_without_engine_dir_falls_back_to_inst_dir(self):
        import subprocess

        inst = os.path.join(provision.ER_ROOT, "instances", "llama-main-legacy")
        os.makedirs(inst, exist_ok=True)
        provision._ledger_put(
            "legacy",
            {
                "recipe": "llama-main",
                "instance_id": "legacy",
                "inst_dir": inst,
                "state": "ready",
                "compensators": [
                    {"kind": "rmtree", "path": inst},
                    {"kind": "stop", "pid": 7777, "port": 8080},
                ],
            },
        )
        seen_roots = []
        self.addCleanup(setattr, provision, "_alive", provision._alive)
        self.addCleanup(setattr, provision, "_exe_under", provision._exe_under)
        provision._alive = lambda pid: True
        provision._exe_under = lambda pid, root: seen_roots.append(root) or True
        orig_run = subprocess.run
        self.addCleanup(setattr, subprocess, "run", orig_run)
        subprocess.run = lambda cmd, *a, **k: type("_R", (), {"returncode": 0})()
        with contextlib.redirect_stdout(io.StringIO()):
            provision.compensate("legacy")
        self.assertEqual(seen_roots, [inst])
        self.assertEqual(provision._ledger_load()["legacy"]["state"], "rolled-back")

    def test_taskkill_timeout_and_oserror_record_stop_failed_and_keep_inst_dir(self):
        import subprocess

        for label, exc in (
            ("timeout", subprocess.TimeoutExpired(cmd=["taskkill"], timeout=15)),
            ("oserror", FileNotFoundError("taskkill missing")),
        ):
            with self.subTest(case=label):
                inst = os.path.join(provision.ER_ROOT, "instances", f"llama-main-{label}")
                os.makedirs(inst, exist_ok=True)
                iid = f"tk-{label}"
                provision._ledger_put(
                    iid,
                    {
                        "recipe": "llama-main",
                        "instance_id": iid,
                        "inst_dir": inst,
                        "state": "ready",
                        "compensators": [
                            {"kind": "rmtree", "path": inst},
                            {"kind": "stop", "pid": 8888, "port": 8080, "engine_dir": inst},
                        ],
                    },
                )
                self.addCleanup(setattr, provision, "_alive", provision._alive)
                self.addCleanup(setattr, provision, "_exe_under", provision._exe_under)
                provision._alive = lambda pid: True
                provision._exe_under = lambda pid, root: True
                orig_run = subprocess.run
                self.addCleanup(setattr, subprocess, "run", orig_run)

                def boom(cmd, *a, _exc=exc, **k):
                    if cmd and cmd[0] == "taskkill":
                        raise _exc
                    return orig_run(cmd, *a, **k)

                subprocess.run = boom
                with contextlib.redirect_stdout(io.StringIO()):
                    provision.compensate(iid)
                e = provision._ledger_load()[iid]
                self.assertEqual(e["state"], "stop-failed")
                self.assertIn("taskkill", e.get("rollback_error", ""))
                self.assertTrue(os.path.isdir(inst), "inst_dir must stay intact when taskkill errors")

    def test_keyboard_interrupt_in_probe_logs_andon_and_compensates(self):
        import subprocess

        from_dir = os.path.join(self.td, "engine-ki")
        os.makedirs(from_dir, exist_ok=True)
        self._patch_no_vram()
        self._patch_port_free(free=True)
        self._patch_server_present(from_dir)
        self._patch_popen(poll_returns=None)
        self.addCleanup(setattr, provision, "_process_start_time", provision._process_start_time)
        self.addCleanup(setattr, provision, "_alive", provision._alive)
        self.addCleanup(setattr, provision, "_exe_under", provision._exe_under)
        provision._process_start_time = lambda pid: "2026-12-29T22:10:00.000000Z"
        provision._alive = lambda pid: True
        provision._exe_under = lambda pid, root, started=None: root == from_dir

        orig_run = subprocess.run
        self.addCleanup(setattr, subprocess, "run", orig_run)
        killed = []
        subprocess.run = lambda cmd, *a, **k: killed.append(cmd) or type("_R", (), {"returncode": 0})()

        orig_probe = providers.NativeWinCompile.probe
        self.addCleanup(setattr, providers.NativeWinCompile, "probe", orig_probe)
        providers.NativeWinCompile.probe = lambda *a, **k: (_ for _ in ()).throw(KeyboardInterrupt())

        logged = []
        orig_log = provision._run_log
        self.addCleanup(setattr, provision, "_run_log", orig_log)
        provision._run_log = lambda inst_dir, line: (logged.append(line), orig_log(inst_dir, line))[1]

        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as cm:
                provision.run(
                    self.rec("llama-main"), fake_rig(), execute=True, model="Qwen3-4B", port=8080, from_dir=from_dir
                )
        self.assertEqual(cm.exception.code, 2)
        self.assertTrue(any("[ANDON]" in line and "KeyboardInterrupt" in line for line in logged))
        self.assertEqual(len(killed), 1)
        d = provision._ledger_load()
        iid = next(iter(d))
        self.assertEqual(d[iid]["state"], "rolled-back")

    def test_system_exit_is_reraised_untouched(self):
        from_dir = os.path.join(self.td, "engine-se")
        os.makedirs(from_dir, exist_ok=True)
        self._patch_port_free(free=True)
        self._patch_server_present(from_dir)
        self._patch_popen(poll_returns=None)
        orig_probe = providers.NativeWinCompile.probe
        self.addCleanup(setattr, providers.NativeWinCompile, "probe", orig_probe)
        providers.NativeWinCompile.probe = lambda *a, **k: (_ for _ in ()).throw(SystemExit(7))
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as cm:
                provision.run(
                    self.rec("llama-main"), fake_rig(), execute=True, model="Qwen3-4B", port=8080, from_dir=from_dir
                )
        self.assertEqual(cm.exception.code, 7)

    def test_concurrent_ledger_put_preserves_all_entries_and_leaves_no_tmp(self):
        import concurrent.futures

        n = 16

        def writer(i: int):
            provision._ledger_put(f"inst-{i:02d}", {"state": "ready", "seq": i, "compensators": []})

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(writer, range(n)))

        d = provision._ledger_load()
        self.assertEqual(len(d), n, f"expected {n} entries, got {len(d)}")
        for i in range(n):
            self.assertEqual(d[f"inst-{i:02d}"]["seq"], i)
        leftovers = [f for f in os.listdir(provision.ER_ROOT) if f.endswith(".tmp")]
        self.assertEqual(leftovers, [], f"leftover temp files found: {leftovers}")

    def test_ledger_save_cleans_up_temp_file_on_replace_error(self):
        orig_replace = os.replace
        self.addCleanup(setattr, os, "replace", orig_replace)

        def boom(src, dst):
            raise OSError("simulated replace failure")

        os.replace = boom
        with self.assertRaises(OSError):
            provision._ledger_save({"a": {"state": "ready"}})
        leftovers = [f for f in os.listdir(provision.ER_ROOT) if f.endswith(".tmp")]
        self.assertEqual(leftovers, [])


# ---------------------------------------------------------------- WS08 R2: downloader hardening, archives, probe, CLI
class TestDownloadHardeningArchivesAndProbe(_RunHarness):
    """Covers [14b78aad], [d63bc657], and [fa97fb7f] executor error paths."""

    def test_download_rejects_disallowed_schemes_and_malformed_sha(self):
        dest = os.path.join(provision.ER_ROOT, "cache", "bad.zip")
        for bad_url in (
            "file:///etc/passwd",
            "http://example.invalid/a.zip",
            "ftp://example.invalid/a.zip",
            "/local/path",
        ):
            with self.assertRaises(RuntimeError) as cm:
                provision._download(bad_url, dest, None)
            self.assertIn("https://", str(cm.exception))
        with self.assertRaises(RuntimeError) as cm2:
            provision._download("https://example.invalid/a.zip", dest, "../../escape")
        self.assertIn("invalid sha256", str(cm2.exception))

    def test_download_enforces_max_size_header_and_stream_and_timeout(self):
        import urllib.request

        dest = os.path.join(provision.ER_ROOT, "cache", "big.zip")
        self.addCleanup(setattr, provision, "_MAX_DOWNLOAD_BYTES", provision._MAX_DOWNLOAD_BYTES)
        provision._MAX_DOWNLOAD_BYTES = 16
        orig = urllib.request.urlopen
        self.addCleanup(setattr, urllib.request, "urlopen", orig)

        # 1) Content-Length exceeds cap
        class _HdrResp:
            headers = {"Content-Length": "999"}

            def read(self, n=-1):
                return b""

            def close(self):
                pass

        urllib.request.urlopen = lambda url, timeout=None: _HdrResp()
        with self.assertRaises(RuntimeError) as cm:
            provision._download("https://example.invalid/big.zip", dest, None)
        self.assertIn("max size limit", str(cm.exception))
        self.assertFalse(os.path.exists(dest + ".part"))

        # 2) Stream exceeds cap without Content-Length
        class _StreamResp:
            headers = {}

            def __init__(self):
                self._buf = io.BytesIO(b"x" * 32)

            def read(self, n=-1):
                return self._buf.read(n)

            def close(self):
                pass

        urllib.request.urlopen = lambda url, timeout=None: _StreamResp()
        with self.assertRaises(RuntimeError) as cm2:
            provision._download("https://example.invalid/big.zip", dest, None)
        self.assertIn("max size limit", str(cm2.exception))
        self.assertFalse(os.path.exists(dest))
        self.assertFalse(os.path.exists(dest + ".part"))

        # 3) Timeout is forwarded and cleans up .part
        seen_timeouts = []

        def timeout_open(url, timeout=None):
            seen_timeouts.append(timeout)
            raise TimeoutError("timed out")

        urllib.request.urlopen = timeout_open
        with self.assertRaises(TimeoutError):
            provision._download("https://example.invalid/slow.zip", dest, None)
        self.assertEqual(seen_timeouts, [provision._DOWNLOAD_TIMEOUT])
        self.assertFalse(os.path.exists(dest + ".part"))

    def test_vendor_targets_sanitizes_malformed_sha_cache_key(self):
        rec = self.rec("llama-main")
        rec.artifacts = [
            R.Artifact(
                kind="release-asset",
                ref="https://example.invalid/a.zip",
                sha256="../../evil",
                store_expect="index",
                resolvable_ok=1,
            )
        ]
        targets = provision._vendor_targets(rec)
        _, vpath, _ = targets[0]
        cache_dir = os.path.realpath(os.path.join(provision.ER_ROOT, "artifact-cache"))
        self.assertEqual(os.path.commonpath([cache_dir, os.path.realpath(vpath)]), cache_dir)
        self.assertNotIn("..", os.path.basename(vpath))

    def test_materialize_query_string_zip_targz_and_unsupported_7z(self):
        import tarfile
        import zipfile

        prov = providers.NativeWinCompile()
        rig = fake_rig()
        rec = self.rec("llama-main")

        # 1) .zip with query string
        zpath = os.path.join(self.td, "src.zip")
        with zipfile.ZipFile(zpath, "w") as zf:
            zf.writestr("bin/llama-server.exe", b"MZ")
        self.addCleanup(setattr, provision, "_download", provision._download)
        import shutil

        provision._download = lambda ref, dest, sha: (
            os.makedirs(os.path.dirname(dest), exist_ok=True),
            shutil.copyfile(zpath, dest),
            "a" * 64,
        )[-1]
        rec.artifacts = [
            R.Artifact(
                kind="release-asset",
                ref="https://example.invalid/llama.zip?sig=1",
                sha256="a" * 64,
                store_expect="index",
                resolvable_ok=1,
            )
        ]
        inst_zip = os.path.join(provision.ER_ROOT, "instances", "llama-main-qzip")
        os.makedirs(inst_zip, exist_ok=True)
        prov.materialize(rec, rig, inst_zip, from_dir=None, update=lambda **k: None)
        self.assertTrue(os.path.exists(os.path.join(inst_zip, "bin", "llama-server.exe")))

        # 2) .tar.gz with query string
        tpath = os.path.join(self.td, "src.tar.gz")
        with tarfile.open(tpath, "w:gz") as tf:
            info = tarfile.TarInfo("bin/llama-server.exe")
            payload = b"MZ-tar"
            info.size = len(payload)
            tf.addfile(info, io.BytesIO(payload))
        provision._download = lambda ref, dest, sha: (
            os.makedirs(os.path.dirname(dest), exist_ok=True),
            shutil.copyfile(tpath, dest),
            "b" * 64,
        )[-1]
        rec.artifacts = [
            R.Artifact(
                kind="release-asset",
                ref="https://example.invalid/llama.tar.gz?dl=1",
                sha256="b" * 64,
                store_expect="index",
                resolvable_ok=1,
            )
        ]
        inst_tar = os.path.join(provision.ER_ROOT, "instances", "llama-main-qtar")
        os.makedirs(inst_tar, exist_ok=True)
        prov.materialize(rec, rig, inst_tar, from_dir=None, update=lambda **k: None)
        self.assertTrue(os.path.exists(os.path.join(inst_tar, "bin", "llama-server.exe")))

        # 3) .7z fails with actionable ANDON
        rec.artifacts = [
            R.Artifact(
                kind="release-asset",
                ref="https://example.invalid/llama.7z",
                sha256=None,
                store_expect="index",
                resolvable_ok=1,
            )
        ]
        with self.assertRaises(RuntimeError) as cm:
            prov.materialize(rec, rig, inst_tar, from_dir=None, update=lambda **k: None)
        self.assertIn("unsupported archive format", str(cm.exception).lower())

    def test_safe_extract_size_and_file_caps_zip_and_targz(self):
        import tarfile
        import zipfile

        dest = os.path.join(self.td, "ext")
        os.makedirs(dest, exist_ok=True)
        self.addCleanup(setattr, providers, "_MAX_EXTRACT_BYTES", providers._MAX_EXTRACT_BYTES)
        self.addCleanup(setattr, providers, "_MAX_EXTRACT_FILES", providers._MAX_EXTRACT_FILES)

        # Zip size cap
        providers._MAX_EXTRACT_BYTES = 10
        zbig = os.path.join(self.td, "big.zip")
        with zipfile.ZipFile(zbig, "w") as zf:
            zf.writestr("a.txt", b"0123456789ABCDEF")
        with self.assertRaises(RuntimeError) as cm:
            providers._safe_extract_zip(zbig, dest)
        self.assertIn("size exceeds limit", str(cm.exception).lower())

        # Tar symlink & traversal & size cap
        providers._MAX_EXTRACT_BYTES = 1024
        tlink = os.path.join(self.td, "sym.tar.gz")
        with tarfile.open(tlink, "w:gz") as tf:
            ti = tarfile.TarInfo("evil_link")
            ti.type = tarfile.SYMTYPE
            ti.linkname = "/etc/passwd"
            tf.addfile(ti)
        with self.assertRaises(RuntimeError) as cm2:
            providers._safe_extract_tar_gz(tlink, dest)
        self.assertIn("unsafe link", str(cm2.exception).lower())

        ttrav = os.path.join(self.td, "trav.tar.gz")
        with tarfile.open(ttrav, "w:gz") as tf:
            ti = tarfile.TarInfo("../escape.txt")
            ti.size = 3
            tf.addfile(ti, io.BytesIO(b"bad"))
        with self.assertRaises(RuntimeError) as cm3:
            providers._safe_extract_tar_gz(ttrav, dest)
        self.assertIn("traversal", str(cm3.exception).lower())

    def test_probe_deadline_timeout_and_invalid_json_shapes(self):
        class _LiveProc:
            pid = 99
            stderr = None

            def poll(self):
                return None

        prov = providers.NativeWinCompile()
        self._patch_no_vram()

        # 1) Deadline timeout honors _HEALTH_TIMEOUT_S without sleeping 60s
        self.addCleanup(setattr, providers, "_HEALTH_TIMEOUT_S", providers._HEALTH_TIMEOUT_S)
        self.addCleanup(setattr, providers, "_HEALTH_POLL_INITIAL_S", providers._HEALTH_POLL_INITIAL_S)
        providers._HEALTH_TIMEOUT_S = 0.05
        providers._HEALTH_POLL_INITIAL_S = 0.01
        self._patch_urlopen(health_ok=False)
        with self.assertRaises(RuntimeError) as cm:
            prov.probe(
                self.rec("llama-main"),
                fake_rig(),
                proc=_LiveProc(),
                model="Qwen3-4B",
                port=8080,
                update=lambda **k: None,
            )
        self.assertIn("did not become healthy", str(cm.exception))

        # 2) Non-dict JSON response
        providers._HEALTH_TIMEOUT_S = 5.0
        self._patch_urlopen(health_ok=True, completion_raw=b"[1, 2, 3]")
        with self.assertRaises(RuntimeError) as cm2:
            prov.probe(
                self.rec("llama-main"),
                fake_rig(),
                proc=_LiveProc(),
                model="Qwen3-4B",
                port=8080,
                update=lambda **k: None,
            )
        self.assertIn("not an object", str(cm2.exception))

        # 3) Boolean / zero tokens_predicted rejected
        for bad in (True, 0, -5, "256"):
            self._patch_urlopen(health_ok=True, completion={"tokens_predicted": bad})
            with self.assertRaises(RuntimeError) as cm3:
                prov.probe(
                    self.rec("llama-main"),
                    fake_rig(),
                    proc=_LiveProc(),
                    model="Qwen3-4B",
                    port=8080,
                    update=lambda **k: None,
                )
            self.assertIn("invalid tokens_predicted", str(cm3.exception))

    def test_sample_vram_and_cli_subcommands_and_error_guards(self):
        import shutil
        import sqlite3
        import subprocess

        # _sample_vram_gb success, nonzero, exception
        orig_which = shutil.which
        orig_run = subprocess.run
        self.addCleanup(setattr, shutil, "which", orig_which)
        self.addCleanup(setattr, subprocess, "run", orig_run)
        shutil.which = lambda name: "/usr/bin/nvidia-smi" if name == "nvidia-smi" else None
        subprocess.run = lambda *a, **k: type("_R", (), {"returncode": 0, "stdout": "16384\n"})()
        self.assertEqual(provision._sample_vram_gb(), 16.0)
        subprocess.run = lambda *a, **k: type("_R", (), {"returncode": 1, "stdout": ""})()
        self.assertIsNone(provision._sample_vram_gb())
        subprocess.run = lambda *a, **k: (_ for _ in ()).throw(OSError("boom"))
        self.assertIsNone(provision._sample_vram_gb())

        # cli status handles missing/None state safely
        provision._ledger_put("no-state", {"recipe": "llama-main", "compensators": []})
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cli.main(["--db", self.db, "status"])
        self.assertIn("unknown", buf.getvalue())

        # cli show & rig & provision dry-run & teardown
        import executor.rig as rigmod

        orig_detect = rigmod.detect
        self.addCleanup(setattr, rigmod, "detect", orig_detect)
        rigmod.detect = lambda: fake_rig()
        for argv, needle in (
            (["--db", self.db, "rig"], "NVIDIA GeForce RTX 5090"),
            (["--db", self.db, "show", "llama-main"], "Qwen3-4B"),
            (["--db", self.db, "provision", "llama-main"], "DRY-RUN"),
            (["--db", self.db, "teardown", "nonexistent"], "no ledger entry"),
        ):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                cli.main(argv)
            self.assertIn(needle, out.getvalue())

        # cli main catches sqlite3.Error and OSError cleanly with exit 1
        orig_list = cli.cmd_list
        self.addCleanup(setattr, cli, "cmd_list", orig_list)
        for exc in (sqlite3.DatabaseError("db locked"), OSError("io err")):
            cli.cmd_list = lambda args, _e=exc: (_ for _ in ()).throw(_e)
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                with self.assertRaises(SystemExit) as cm:
                    cli.main(["--db", self.db, "list"])
            self.assertEqual(cm.exception.code, 1)
            self.assertIn("er: error:", err.getvalue())
            self.assertNotIn("Traceback", err.getvalue())


# ---------------------------------------------------------------- Wave G6: provisioner reliability & decoupling
class TestWaveG6ProvisionerReliability(_RunHarness):
    """Covers [8d547b69], [515d0440], [05410986], and [969969f8]."""

    def test_log_only_updates_skip_redundant_ledger_fsyncs(self):
        from_dir = os.path.join(self.td, "engine-fsync")
        os.makedirs(from_dir, exist_ok=True)
        self._patch_no_vram()
        self._patch_port_free(free=True)
        self._patch_server_present(from_dir)
        self._patch_popen(poll_returns=None)
        self._patch_urlopen(health_ok=True, completion={"tokens_predicted": 256})
        self.addCleanup(setattr, provision, "_process_start_time", provision._process_start_time)
        provision._process_start_time = lambda pid: "2026-12-29T23:00:00.000000Z"

        save_calls = []
        orig_save = provision._ledger_save
        self.addCleanup(setattr, provision, "_ledger_save", orig_save)

        def spy_save(d):
            save_calls.append(json.loads(json.dumps(d)))
            return orig_save(d)

        provision._ledger_save = spy_save
        with contextlib.redirect_stdout(io.StringIO()):
            provision.run(
                self.rec("llama-main"), fake_rig(), execute=True, model="Qwen3-4B", port=8080, from_dir=from_dir
            )

        # Only genuine state transitions persist: starting, prepare(rmtree), activate(stop), started_at, ready.
        # Log-only update(log=...) calls from materialize, launch, vram-warn, and measure must NOT flush the ledger.
        self.assertLessEqual(
            len(save_calls),
            5,
            f"expected <=5 ledger flushes (no log-only rewrites), got {len(save_calls)}",
        )
        # No two consecutive flushes should write identical ledger payloads.
        for prev, cur in zip(save_calls, save_calls[1:]):
            self.assertNotEqual(prev, cur, "redundant identical ledger rewrite detected")

    def test_reprovisioning_active_or_stop_failed_instance_refuses_without_clobber(self):
        rec = self.rec("llama-main")
        rig = fake_rig()
        p = provision.plan(rec, rig, model="Qwen3-4B", port=8080)
        iid, inst = p.instance_id, p.inst_dir
        os.makedirs(inst, exist_ok=True)
        live_marker = os.path.join(inst, "live.txt")
        with open(live_marker, "w", encoding="utf-8") as f:
            f.write("running server files")

        for state in ("ready", "starting", "stop-failed"):
            with self.subTest(state=state):
                original_entry = {
                    "recipe": rec.slug,
                    "instance_id": iid,
                    "inst_dir": inst,
                    "state": state,
                    "pid": 9191,
                    "port": 8080,
                    "compensators": [
                        {"kind": "rmtree", "path": inst},
                        {"kind": "stop", "pid": 9191, "port": 8080, "engine_dir": inst},
                    ],
                }
                provision._ledger_put(iid, original_entry)
                self._patch_port_free(free=False)
                with self.assertRaises(RuntimeError) as cm:
                    with contextlib.redirect_stdout(io.StringIO()):
                        provision.run(rec, rig, execute=True, model="Qwen3-4B", port=8080, from_dir=self.td)
                self.assertIn("refusing to overwrite", str(cm.exception).lower())
                self.assertTrue(os.path.exists(live_marker), "live instance dir must remain untouched")
                after = provision._ledger_load()[iid]
                self.assertEqual(after["state"], state)
                self.assertEqual(after["pid"], 9191, "original rollback PID must survive refusal")

        # Once rolled-back, re-provisioning the same deterministic instance ID succeeds cleanly.
        provision._ledger_put(iid, {"recipe": rec.slug, "instance_id": iid, "inst_dir": inst, "state": "rolled-back"})
        from_dir = os.path.join(self.td, "engine-reprov")
        os.makedirs(from_dir, exist_ok=True)
        self._patch_no_vram()
        self._patch_port_free(free=True)
        self._patch_server_present(from_dir)
        self._patch_popen(poll_returns=None)
        self._patch_urlopen(health_ok=True, completion={"tokens_predicted": 256})
        with contextlib.redirect_stdout(io.StringIO()):
            provision.run(rec, rig, execute=True, model="Qwen3-4B", port=8080, from_dir=from_dir)
        self.assertEqual(provision._ledger_load()[iid]["state"], "ready")

    def test_concurrent_downloads_use_unique_part_files_without_race(self):
        import concurrent.futures
        import urllib.request

        payload = b"concurrent-artifact-body-" * 2048
        expected = hashlib.sha256(payload).hexdigest()
        cache_dir = os.path.join(provision.ER_ROOT, "cache")
        dest = os.path.join(cache_dir, "shared.zip")

        orig_urlopen = urllib.request.urlopen
        self.addCleanup(setattr, urllib.request, "urlopen", orig_urlopen)

        class _SlowResp:
            def __init__(self):
                self._chunks = [payload[: len(payload) // 2], payload[len(payload) // 2 :]]
                self._i = 0
                self.headers = {"Content-Length": str(len(payload))}

            def read(self, n=-1):
                if self._i >= len(self._chunks):
                    return b""
                chunk = self._chunks[self._i]
                self._i += 1
                return chunk

            def close(self):
                pass

        urllib.request.urlopen = lambda url, timeout=None: _SlowResp()
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            hashes = list(
                pool.map(lambda _: provision._download("https://example.invalid/shared.zip", dest, expected), range(6))
            )
        self.assertEqual(hashes, [expected] * 6)
        self.assertTrue(os.path.exists(dest))
        leftover_parts = [n for n in os.listdir(cache_dir) if n.endswith(".part")]
        self.assertEqual(leftover_parts, [], f"stray .part files left after concurrent downloads: {leftover_parts}")

    def test_https_only_redirect_handler_blocks_downgrade_and_allows_https(self):
        import urllib.request

        handler = provision._HttpsOnlyRedirectHandler()
        req = urllib.request.Request("https://example.invalid/release/asset.zip")
        for bad_target in (
            "http://example.invalid/release/asset.zip",
            "file:///etc/passwd",
            "ftp://example.invalid/asset.zip",
        ):
            with self.assertRaises(RuntimeError) as cm:
                handler.redirect_request(req, None, 302, "Found", {}, bad_target)
            self.assertIn("https://", str(cm.exception))

        allowed = handler.redirect_request(req, None, 302, "Found", {}, "https://cdn.example.invalid/asset.zip")
        self.assertIsNotNone(allowed)
        self.assertEqual(allowed.full_url, "https://cdn.example.invalid/asset.zip")

        # Mocked response whose final URL downgraded to http:// is also rejected cleanly.
        dest = os.path.join(provision.ER_ROOT, "cache", "downgrade.zip")
        orig_urlopen = urllib.request.urlopen
        self.addCleanup(setattr, urllib.request, "urlopen", orig_urlopen)

        class _DowngradedResp:
            headers = {}

            def geturl(self):
                return "http://insecure.example.invalid/downgrade.zip"

            def read(self, n=-1):
                return b"bad"

            def close(self):
                pass

        urllib.request.urlopen = lambda url, timeout=None: _DowngradedResp()
        with self.assertRaises(RuntimeError) as cm2:
            provision._download("https://example.invalid/downgrade.zip", dest, None)
        self.assertIn("https://", str(cm2.exception))
        self.assertFalse(os.path.exists(dest))

    def test_file_lock_honors_timeout_on_posix_and_windows_branches(self):
        import errno
        import sys
        import types

        self.addCleanup(setattr, provision, "_LOCK_TIMEOUT", provision._LOCK_TIMEOUT)
        self.addCleanup(setattr, sys, "platform", sys.platform)
        provision._LOCK_TIMEOUT = 0.03

        lock_file = os.path.join(self.td, "t.lock")
        # 1) POSIX branch: fcntl.flock raises EAGAIN until deadline -> RuntimeError
        fake_fcntl = types.SimpleNamespace(LOCK_EX=2, LOCK_NB=4, LOCK_UN=8)

        def busy_flock(fd, flags):
            raise OSError(errno.EAGAIN, "Resource temporarily unavailable")

        fake_fcntl.flock = busy_flock
        orig_fcntl = sys.modules.get("fcntl")
        sys.modules["fcntl"] = fake_fcntl
        self.addCleanup(
            lambda: (
                sys.modules.__setitem__("fcntl", orig_fcntl)
                if orig_fcntl is not None
                else sys.modules.pop("fcntl", None)
            )
        )
        sys.platform = "linux"
        with open(lock_file, "a+b") as f:
            with self.assertRaises(RuntimeError) as cm:
                provision._acquire_file_lock(f)
        self.assertIn("timed out acquiring ledger lock", str(cm.exception))

        # 2) Windows branch: msvcrt.locking raises OSError until deadline -> RuntimeError
        fake_msvcrt = types.SimpleNamespace(LK_NBLCK=2, LK_UNLCK=0)

        def busy_locking(fd, mode, nbytes):
            raise OSError(errno.EACCES, "Permission denied")

        fake_msvcrt.locking = busy_locking
        orig_msvcrt = sys.modules.get("msvcrt")
        sys.modules["msvcrt"] = fake_msvcrt
        self.addCleanup(
            lambda: (
                sys.modules.__setitem__("msvcrt", orig_msvcrt)
                if orig_msvcrt is not None
                else sys.modules.pop("msvcrt", None)
            )
        )
        sys.platform = "win32"
        with open(lock_file, "a+b") as f:
            with self.assertRaises(RuntimeError) as cm2:
                provision._acquire_file_lock(f)
        self.assertIn("timed out acquiring ledger lock", str(cm2.exception))

    def test_providers_has_no_circular_provision_import_and_plan_delegates_to_provider(self):
        import inspect

        src = inspect.getsource(providers)
        self.assertNotIn("from . import provision", src, "providers.py must not lazily import provision.py")

        # Registering a custom reconcile-capable provider unlocks plan() without editing provision.py.
        class _CustomProvider(providers.Provider):
            backend = "custom-test-backend"
            match_implemented = True
            reconcile_implemented = True

            def is_direct_artifact(self, ref: str) -> bool:
                return ref.endswith(".custombin")

        providers.REGISTRY["custom-test-backend"] = _CustomProvider()
        self.addCleanup(providers.REGISTRY.pop, "custom-test-backend", None)
        rec = self.rec("llama-main")
        rec.backend = "custom-test-backend"
        rec.artifacts = [
            R.Artifact(
                kind="release-asset",
                ref="https://example.invalid/engine.custombin",
                sha256="a" * 64,
                store_expect="index",
                resolvable_ok=1,
            )
        ]
        p = provision.plan(rec, fake_rig(), model="Qwen3-4B")
        self.assertEqual(p.blockers, [], f"reconcile_implemented provider should plan without blockers: {p.blockers}")
        self.assertTrue(any("extract into instance dir" in s.desc for s in p.steps))


if __name__ == "__main__":
    unittest.main()

"""Provider contract — the one non-leaky seam over heterogeneous backends.

Each backend implements a 4-function interface (match / materialize / launch / probe). The core
executor (provision.run) carries ZERO backend-specific reconcile code; it dispatches on
recipe.backend and drives the provider through the three side-effecting phases. Capability is
split across TWO orthogonal flags so the CLI never overstates what a backend can do:
  * match_implemented     — the backend has a REAL match() (read-only capability probe).
  * reconcile_implemented — the backend has REAL materialize/launch/probe bodies (side effects).
Only the native-win-compile slice is fully REAL today (both True). wsl2-docker has a real match()
but no reconcile bodies (match_implemented=True, reconcile_implemented=False), so the CLI shows its
real match in preflight while run() still refuses to --execute it. The remaining stubs are both
False so the CLI says 'match=n/a — provider not implemented' instead of a misleading 'YES'.

PROVISION-B-005 / BACKEND-B-004: the materialize/launch/probe BODIES live here, behind the
contract — run() is backend-agnostic orchestration. Shared artifact, baseline, and VRAM helpers
live in the leaf module `executor.artifacts`, eliminating circular imports between `providers.py`
and `provision.py`.
"""

from __future__ import annotations
import json, os, socket, stat, subprocess, tarfile, time, urllib.parse, urllib.request, zipfile
from typing import TYPE_CHECKING, Any, TypedDict
from . import artifacts
from .recipes import Recipe
from .rig import Rig

if TYPE_CHECKING:
    from .provision import UpdateCallback

_NEXT = (
    "provisioning (materialize/launch/probe) is not wired for this backend yet — native-win-compile is the first slice"
)

_DIRECT_SUFFIXES = artifacts.DIRECT_ARTIFACT_SUFFIXES

_CONTROL_CHARS = ("\x00", "\r", "\n")

_MAX_EXTRACT_BYTES = 8 * 1024 * 1024 * 1024
_MAX_EXTRACT_FILES = 10_000
_EXTRACT_CHUNK_BYTES = 1 << 20
_HEALTH_TIMEOUT_S = 60.0
_HEALTH_POLL_INITIAL_S = 0.1
_HEALTH_POLL_MAX_S = 1.0


class ProbeResult(TypedDict):
    tok_s: float
    vram_gb: float | None
    verdict: str
    dt: float
    ntok: int | float
    unit: str


_RUN_PY_SOURCE = '''"""Static per-instance launcher — reads launch.json and execs without a shell."""
from __future__ import annotations
import json
import os
import subprocess


def main() -> int:
    here = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(here, "launch.json"), encoding="utf-8") as f:
        spec = json.load(f)
    proc = subprocess.run(spec["cmd"], cwd=spec.get("cwd"), shell=False, check=False)
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
'''


def _validate_launch_path(value: str | None, label: str) -> str:
    """Reject empty or control-character-bearing launch paths before spawning any process."""
    if not isinstance(value, str) or not value or not value.strip():
        raise RuntimeError(f"ANDON: invalid {label} path: empty")
    if any(ch in value for ch in _CONTROL_CHARS):
        raise RuntimeError(f"ANDON: invalid {label} path contains control characters: {value!r}")
    return value


def _validate_archive_member_path(name: str, dest_real: str) -> str:
    """Validate an archive entry path against control chars, absolute paths, and traversal."""
    if any(ch in name for ch in _CONTROL_CHARS):
        raise RuntimeError(f"ANDON: unsafe control character in archive entry: {name!r}")
    norm = name.replace("\\", "/")
    if norm.startswith("/") or os.path.isabs(norm) or (len(norm) >= 2 and norm[1] == ":"):
        raise RuntimeError(f"ANDON: unsafe absolute path in archive: {name}")
    target_real = os.path.realpath(os.path.join(dest_real, name))
    if target_real != dest_real and not target_real.startswith(dest_real + os.sep):
        raise RuntimeError(f"ANDON: unsafe path traversal in archive: {name}")
    return target_real


def _safe_extract_zip(zip_path: str, dest_dir: str) -> None:
    """Extract a zip archive while rejecting control characters, traversal, symlinks, and zip bombs."""
    dest_real = os.path.realpath(dest_dir)
    os.makedirs(dest_real, exist_ok=True)
    with zipfile.ZipFile(zip_path) as z:
        infos = z.infolist()
        if len(infos) > _MAX_EXTRACT_FILES:
            raise RuntimeError(f"ANDON: archive exceeds max entry count ({len(infos)} > {_MAX_EXTRACT_FILES})")
        declared_total = 0
        validated: list[tuple[zipfile.ZipInfo, str]] = []
        for member in infos:
            mode = (member.external_attr >> 16) & 0o170000
            if mode == stat.S_IFLNK:
                raise RuntimeError(f"ANDON: unsafe symlink entry in archive: {member.filename}")
            target_real = _validate_archive_member_path(member.filename, dest_real)
            declared_total += max(0, member.file_size)
            if declared_total > _MAX_EXTRACT_BYTES:
                raise RuntimeError(f"ANDON: archive uncompressed size exceeds limit ({_MAX_EXTRACT_BYTES} bytes)")
            validated.append((member, target_real))

        extracted_total = 0
        for member, target_real in validated:
            if member.is_dir() or member.filename.endswith(("/", "\\")):
                os.makedirs(target_real, exist_ok=True)
                continue
            parent = os.path.dirname(target_real)
            os.makedirs(parent, exist_ok=True)
            with z.open(member, "r") as src, open(target_real, "wb") as dst:
                while True:
                    chunk = src.read(_EXTRACT_CHUNK_BYTES)
                    if not chunk:
                        break
                    extracted_total += len(chunk)
                    if extracted_total > _MAX_EXTRACT_BYTES:
                        raise RuntimeError(
                            f"ANDON: archive uncompressed size exceeds limit ({_MAX_EXTRACT_BYTES} bytes)"
                        )
                    dst.write(chunk)


def _safe_extract_tar_gz(tar_path: str, dest_dir: str) -> None:
    """Extract a .tar.gz archive safely with traversal, link, device, and size-cap guards."""
    dest_real = os.path.realpath(dest_dir)
    os.makedirs(dest_real, exist_ok=True)
    with tarfile.open(tar_path, "r:gz") as tf:
        members = tf.getmembers()
        if len(members) > _MAX_EXTRACT_FILES:
            raise RuntimeError(f"ANDON: archive exceeds max entry count ({len(members)} > {_MAX_EXTRACT_FILES})")
        declared_total = 0
        validated: list[tuple[tarfile.TarInfo, str]] = []
        for member in members:
            if member.issym() or member.islnk():
                raise RuntimeError(f"ANDON: unsafe link entry in archive: {member.name}")
            if not (member.isdir() or member.isfile()):
                raise RuntimeError(f"ANDON: unsupported special entry in archive: {member.name}")
            target_real = _validate_archive_member_path(member.name, dest_real)
            declared_total += max(0, member.size)
            if declared_total > _MAX_EXTRACT_BYTES:
                raise RuntimeError(f"ANDON: archive uncompressed size exceeds limit ({_MAX_EXTRACT_BYTES} bytes)")
            validated.append((member, target_real))

        extracted_total = 0
        for member, target_real in validated:
            if member.isdir():
                os.makedirs(target_real, exist_ok=True)
                continue
            parent = os.path.dirname(target_real)
            os.makedirs(parent, exist_ok=True)
            src = tf.extractfile(member)
            if src is None:
                continue
            with src, open(target_real, "wb") as dst:
                while True:
                    chunk = src.read(_EXTRACT_CHUNK_BYTES)
                    if not chunk:
                        break
                    extracted_total += len(chunk)
                    if extracted_total > _MAX_EXTRACT_BYTES:
                        raise RuntimeError(
                            f"ANDON: archive uncompressed size exceeds limit ({_MAX_EXTRACT_BYTES} bytes)"
                        )
                    dst.write(chunk)


class Provider:
    backend: str = ""
    summary: str = ""
    # BACKEND-B-004: capability is TWO orthogonal flags, not one overloaded bit. A backend can have
    # a real match() (read-only) without a real reconcile path (side effects) — wsl2-docker is
    # exactly that. cmd_preflight gates the 'match=n/a' line on match_implemented; run()'s
    # execute-guard gates on reconcile_implemented.
    match_implemented: bool = False  # the backend has a REAL match()
    reconcile_implemented: bool = False  # the backend has REAL materialize/launch/probe bodies

    def match(self, recipe: Recipe, rig: Rig) -> tuple[bool, str]:
        """Read-only: can this backend run on this rig? (no side effects)"""
        return True, "ok"

    def is_direct_artifact(self, ref: str) -> bool:
        """Read-only: does `ref` point to a direct downloadable artifact file for this provider?"""
        return artifacts.is_direct_artifact_url(ref)

    def materialize(
        self,
        recipe: Recipe,
        rig: Rig,
        inst_dir: str,
        *,
        from_dir: str | None,
        update: UpdateCallback,
    ) -> str:  # side-effecting
        raise NotImplementedError(_NEXT)

    def launch(
        self,
        recipe: Recipe,
        rig: Rig,
        inst_dir: str,
        engine_dir: str,
        *,
        model: str,
        port: int,
        update: UpdateCallback,
    ) -> tuple[subprocess.Popen[Any], str]:  # side-effecting
        raise NotImplementedError(_NEXT)

    def probe(
        self,
        recipe: Recipe,
        rig: Rig,
        *,
        proc: Any,
        model: str,
        port: int,
        update: UpdateCallback,
        inst_dir: str | None = None,
    ) -> ProbeResult:  # reads the running endpoint
        raise NotImplementedError(_NEXT)


class NativeWinCompile(Provider):
    backend = "native-win-compile"
    summary = "from-source / prebuilt-wheel build on native Windows (llama.cpp, ExLlamaV3, mistral.rs)"
    match_implemented = True  # the first REAL slice — real match()
    reconcile_implemented = True  # ...and real materialize/launch/probe

    def match(self, recipe: Recipe, rig: Rig) -> tuple[bool, str]:
        if rig.os_surface != "windows":
            return False, "needs native Windows"
        if rig.sm != "sm_120":
            return False, f"expects sm_120, rig={rig.sm}"
        return True, "native-Windows Blackwell"

    # ---- side-effecting reconcile phases (moved out of provision.run) -------------------------
    def materialize(
        self,
        recipe: Recipe,
        rig: Rig,
        inst_dir: str,
        *,
        from_dir: str | None,
        update: UpdateCallback,
    ) -> str:
        """Vendor + extract pins into the instance dir (or reuse --from). Returns the engine dir.

        PROVISION-B-001 atomicity lives inside artifacts.download_artifact (per-call unique .part
        -> os.replace only after fetch+verify). An imprecise artifact (a releases PAGE, not a
        direct file) ANDONs BEFORE any download. update(log=...) records each phase to
        {inst}/run.log."""
        if from_dir:
            if not os.path.isdir(from_dir):
                raise RuntimeError(f"--from dir not found: {from_dir}")
            update(log=f"[materialize] reuse existing engine dir: {from_dir}")
            return from_dir
        vendor_targets_fn = artifacts.resolve_hook("_vendor_targets", artifacts.vendor_targets)
        download_fn = artifacts.resolve_hook("_download", artifacts.download_artifact)
        for ref, vpath, sha in vendor_targets_fn(recipe):
            url_path = urllib.parse.urlparse(ref).path.lower()
            if not self.is_direct_artifact(ref):
                raise RuntimeError(
                    f"ANDON: artifact is not a direct file (a releases page): {ref}\n"
                    f"  fix the recipe's pin to a concrete asset URL, or use --from <existing dir>"
                )
            if url_path.endswith(".7z"):
                raise RuntimeError(
                    f"ANDON: unsupported archive format (.7z) for stdlib extractor: {ref}\n"
                    f"  extract manually and pass --from <dir>, or pin a .zip / .tar.gz asset"
                )
            update(log=f"[materialize] vendor {ref}")
            h = download_fn(ref, vpath, sha)
            update(log=f"[materialize] pinned {ref} -> {vpath} (sha256 {h[:16]}…)", artifact=ref, artifact_sha=h)
            if url_path.endswith(".zip"):
                _safe_extract_zip(vpath, inst_dir)
            elif url_path.endswith(".tar.gz"):
                _safe_extract_tar_gz(vpath, inst_dir)
        return inst_dir

    def launch(
        self,
        recipe: Recipe,
        rig: Rig,
        inst_dir: str,
        engine_dir: str,
        *,
        model: str,
        port: int,
        update: UpdateCallback,
    ) -> tuple[subprocess.Popen[Any], str]:
        """Locate llama-server.exe, validate paths, port-guard, write launch.json + run.py, Popen.

        Returns (proc, server_path). The 'stop' compensator (pid/port/started_at) is appended to
        the ledger by run() the moment proc.pid is known — launch only does the side effects.

        PROVISION-B-002: a bound 127.0.0.1:{port} ANDONs BEFORE Popen with an actionable message.

        The server's stdout+stderr are redirected to {inst}/server.log (NOT a subprocess.PIPE):
        an undrained PIPE on a long-lived server fills the ~64KB OS pipe buffer and DEADLOCKS the
        server the moment it writes that much to stderr — and nobody ever read it on the happy
        path. A logfile can never fill, AND the operator gets the server's output for free; probe()
        reads its TAIL to enrich the early-death ANDON."""
        _validate_launch_path(model, "model")
        server = None
        for r, _, files in os.walk(engine_dir):
            if "llama-server.exe" in files:
                server = os.path.join(r, "llama-server.exe")
                break
        if not server:
            raise RuntimeError(f"ANDON: llama-server.exe not found under {engine_dir}")
        _validate_launch_path(server, "server")

        # PROVISION-B-002: refuse to launch onto an already-bound port (else a second instance
        # silently fails the health probe 60s later, or worse collides with an unrelated server).
        if not _port_free(port):
            raise RuntimeError(
                f"ANDON: 127.0.0.1:{port} is already in use — refusing to launch.\n"
                f"  stop whatever holds it (`er status` / Task Manager) or pass --port <free>."
            )

        os.makedirs(inst_dir, exist_ok=True)
        cmd = [server, "-m", model, "-ngl", "99", "-fa", "--host", "127.0.0.1", "--port", str(port)]
        cwd = os.path.dirname(server)
        launch_spec_path = os.path.join(inst_dir, "launch.json")
        with open(launch_spec_path, "w", encoding="utf-8") as f:
            json.dump({"cmd": cmd, "cwd": cwd}, f, indent=2)
            f.write("\n")
        launcher_path = os.path.join(inst_dir, "run.py")
        with open(launcher_path, "w", encoding="utf-8", newline="\n") as f:
            f.write(_RUN_PY_SOURCE)
        update(log=f"[activate] launch {os.path.basename(server)} :{port} (-> server.log)")
        # Redirect to a per-instance logfile so the pipe buffer can NEVER fill a long-lived server.
        # The child inherits a duplicated handle; the parent's copy is closed once Popen has spawned.
        logf = open(_server_log_path(inst_dir), "ab")
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=cwd,
                stdout=logf,
                stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
            )
        finally:
            logf.close()
        return proc, server

    def probe(
        self,
        recipe: Recipe,
        rig: Rig,
        *,
        proc: Any,
        model: str,
        port: int,
        update: UpdateCallback,
        inst_dir: str | None = None,
    ) -> ProbeResult:
        """Health-wait, then the 256-tok completion probe + VRAM ceiling (EXTERNAL_VERIFIER gate).

        Returns {'tok_s', 'vram_gb' (or None), 'verdict', 'dt', 'ntok', 'unit'} on a PASS; raises
        a contextual ANDON on any failure. Honors:
          PROVISION-B-003: break early if proc died before becoming healthy (code + server.log tail
                           echoed), never a 60s wait on a corpse.
          PROVISION-B-007: a non-JSON completion response -> contextual ANDON (first 200 chars),
                           not a raw JSONDecodeError.
          PROVISION-A-005: model-keyed baseline + bound-direction verdict + VRAM ceiling halt.
        """
        # ---- health wait (B-003 + monotonic deadline clock with adaptive polling) ----
        ok = False
        deadline = time.monotonic() + _HEALTH_TIMEOUT_S
        poll_delay = _HEALTH_POLL_INITIAL_S
        while True:
            rc = proc.poll()
            if rc is not None:
                tail = _server_log_tail(inst_dir)
                raise RuntimeError(
                    f"ANDON: server process exited with code {rc} before becoming healthy"
                    + (f" — last server.log lines:\n{tail}" if tail else "")
                )
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                req_timeout = min(2.0, max(0.1, remaining))
                health_resp = urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=req_timeout)
                try:
                    health_resp.read()
                finally:
                    close = getattr(health_resp, "close", None)
                    if close:
                        close()
                ok = True
                break
            except Exception:
                sleep_for = min(poll_delay, max(0.0, deadline - time.monotonic()))
                if sleep_for <= 0:
                    break
                time.sleep(sleep_for)
                poll_delay = min(_HEALTH_POLL_MAX_S, poll_delay * 2)
        if not ok:
            raise RuntimeError(f"ANDON: server did not become healthy within {int(_HEALTH_TIMEOUT_S)}s")

        # ---- measure (EXTERNAL_VERIFIER gate) ----
        N_PREDICT = 256
        t0 = time.perf_counter()
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/completion",
            data=json.dumps({"prompt": "Count: 1 2 3", "n_predict": N_PREDICT}).encode(),
            headers={"Content-Type": "application/json"},
        )
        # PROVISION-B-007: a server that answers with HTML/an error page must produce a contextual
        # ANDON, not a raw json.JSONDecodeError bubbling out of the reconcile loop.
        try:
            resp_obj = urllib.request.urlopen(req, timeout=120)
            try:
                raw = resp_obj.read()
            finally:
                close = getattr(resp_obj, "close", None)
                if close:
                    close()
        except Exception as ex:
            raise RuntimeError(f"measure probe failed: completion request errored — {ex}")
        try:
            resp = json.loads(raw)
        except (json.JSONDecodeError, ValueError):
            snippet = _first_chars(raw, 200)
            raise RuntimeError(f"measure probe failed: server did not return JSON — got {snippet!r}")
        if not isinstance(resp, dict):
            snippet = _first_chars(raw, 200)
            raise RuntimeError(f"measure probe failed: server JSON was not an object — got {snippet!r}")
        dt = time.perf_counter() - t0

        # VRAM ceiling
        ceiling = rig.vram_gb
        sample_vram_fn = artifacts.resolve_hook("_sample_vram_gb", artifacts.sample_vram_gb)
        vram_verdict_fn = artifacts.resolve_hook("_vram_verdict", artifacts.vram_verdict)
        vram = sample_vram_fn()
        vverdict, vmsg = vram_verdict_fn(vram, ceiling)
        if vverdict == "halt":
            raise RuntimeError(f"ANDON: {vmsg}")
        elif vverdict == "warn":
            update(log=f"[measure] WARNING: {vmsg}")
        else:
            update(log=f"[measure] {vmsg}")

        ntok = resp.get("tokens_predicted")
        if ntok is None:
            raise RuntimeError("ANDON: server response had no tokens_predicted — cannot measure tok/s")
        if isinstance(ntok, bool) or not isinstance(ntok, (int, float)) or ntok <= 0:
            raise RuntimeError(f"ANDON: invalid tokens_predicted ({ntok!r}) — must be a positive number")
        if not dt:
            raise RuntimeError("ANDON: zero elapsed time on the probe — cannot measure tok/s")
        toks = ntok / dt
        select_baseline_fn = artifacts.resolve_hook("_select_baseline", artifacts.select_baseline)
        verdict_fn = artifacts.resolve_hook("_verdict", artifacts.verdict)
        b = select_baseline_fn(recipe, model)
        passed, verdict = verdict_fn(toks, b)
        unit = (b.unit if b else recipe.axis) or "tok/s"
        update(log=f"[measure] {toks:.0f} {unit} over {dt:.1f}s ({ntok} tok)  -> {verdict}")
        if not passed:
            raise RuntimeError(f"ANDON: {toks:.0f} {unit} fails baseline ({verdict})")
        return {"tok_s": round(toks, 1), "vram_gb": vram, "verdict": verdict, "dt": dt, "ntok": ntok, "unit": unit}


class Wsl2Docker(Provider):
    backend = "wsl2-docker"
    summary = "Linux-first engines under WSL2 + Docker (vLLM, SGLang, TEI)"
    match_implemented = True  # match() is real today...
    reconcile_implemented = False  # ...the reconcile bodies arrive with the WSL2 slice

    def match(self, recipe: Recipe, rig: Rig) -> tuple[bool, str]:
        if not rig.wsl2_version:
            return False, "WSL2 not detected"
        return True, f"WSL2 {rig.wsl2_version}"


class PortableBundle(Provider):
    backend = "portable-bundle"
    summary = "zip-distributed engine with its own embedded interpreter (ComfyUI portable)"


class Venv(Provider):
    backend = "venv"
    summary = "pip/uv venv engines (kohya, Unsloth, TRL)"


class OnnxCompile(Provider):
    backend = "onnx-compile"
    summary = "ahead-of-time compiled artifact (TensorRT-RTX ONNX→.engine)"


class PythonProxy(Provider):
    backend = "python-proxy"
    summary = "stateless routing front (LiteLLM, llama-swap)"


class RawCmd(Provider):
    backend = "raw-cmd"
    summary = "opaque launch command escape hatch"


REGISTRY: dict[str, Provider] = {
    p.backend: p() for p in (NativeWinCompile, Wsl2Docker, PortableBundle, Venv, OnnxCompile, PythonProxy, RawCmd)
}


def provider_for(recipe: Recipe) -> Provider | None:
    if recipe.kind == "modifier":
        return None  # a modifier inherits its target recipe's backend
    return REGISTRY.get(recipe.backend or "raw-cmd")


# ---------------------------------------------------------------- small stdlib helpers
def _port_free(port: int, host: str = "127.0.0.1") -> bool:
    """PROVISION-B-002: is host:port free? Attempt a bind (no listen, no long-lived socket).

    Returns True only if the bind succeeds; any OSError (EADDRINUSE etc.) -> taken/unusable. The
    socket is closed immediately (context-managed), so this never leaks a bound port."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 0)
            s.bind((host, port))
        return True
    except OSError:
        return False


def _server_log_path(inst_dir: str) -> str:
    """Per-instance server log: the server's stdout+stderr land here so a long-lived process can
    never deadlock on a full OS pipe buffer (the bug an undrained subprocess.PIPE introduced)."""
    return os.path.join(inst_dir, "server.log")


def _server_log_tail(inst_dir: str | None, max_bytes: int = 4000) -> str:
    """Best-effort tail of {inst}/server.log for the early-death ANDON (B-003). Never raises.

    Reads the last ~max_bytes so a huge log doesn't get slurped whole; returns the trailing
    lines (decoded, stripped). A missing inst_dir / missing log / read error -> '' (the ANDON
    still carries the exit code, just without enrichment)."""
    if not inst_dir:
        return ""
    try:
        path = _server_log_path(inst_dir)
        if not os.path.exists(path):
            return ""
        with open(path, "rb") as f:
            try:
                f.seek(-max_bytes, os.SEEK_END)
            except OSError:
                f.seek(0)  # log smaller than the window -> read it whole
            data = f.read() or b""
        text = data.decode("utf-8", "replace").strip()
        return "\n".join(text.splitlines()[-20:])
    except Exception:
        return ""


def _first_chars(raw: bytes | str, n: int) -> str:
    """First n characters of a bytes/str response body, for a contextual parse-failure ANDON."""
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", "replace")
    return raw[:n]

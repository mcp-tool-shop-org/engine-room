"""Shared artifact download, verification, baseline verdict, and VRAM sampling helpers.

Leaf module imported by both `executor.providers` and `executor.provision` so provider
implementations never import `executor.provision` (no circular coupling).
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.parse
import urllib.request
from typing import Any, TypeVar

from .recipes import Baseline, Recipe

_LOG = logging.getLogger(__name__)

DIRECT_ARTIFACT_SUFFIXES = (".zip", ".whl", ".tar.gz", ".7z")
_DOWNLOAD_TIMEOUT = 60.0
_MAX_DOWNLOAD_BYTES = 4 * 1024 * 1024 * 1024
_DOWNLOAD_CHUNK_BYTES = 1 << 20
_ALLOWED_DOWNLOAD_SCHEMES = frozenset({"https"})
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_STDLIB_URLOPEN = urllib.request.urlopen

_T = TypeVar("_T")


def _provision_attr(name: str, default: _T) -> _T:
    """Read an optional override from an already-loaded `executor.provision` module without importing it."""
    mod = sys.modules.get("executor.provision")
    if mod is None:
        return default
    return getattr(mod, name, default)


def resolve_hook(name: str, default: _T) -> _T:
    """Resolve an overridable helper hook (supports test monkeypatches on `executor.provision`)."""
    return _provision_attr(name, default)


def is_direct_artifact_url(ref: str) -> bool:
    """Return True if `ref`'s URL path ends with a supported direct artifact suffix."""
    url_path = urllib.parse.urlparse(ref).path.lower()
    return url_path.endswith(DIRECT_ARTIFACT_SUFFIXES)


def normalize_sha256(sha: str | None) -> str | None:
    """Validate an optional sha256 pin. None/''/'<sha256>' -> None; malformed -> RuntimeError."""
    if sha is None or sha in ("", "<sha256>"):
        return None
    if not isinstance(sha, str) or not _SHA256_RE.fullmatch(sha):
        raise RuntimeError(f"ANDON: invalid sha256 pin (must be 64 hex chars): {sha!r}")
    return sha.lower()


def vendor_targets(recipe: Recipe, er_root: str | None = None) -> list[tuple[str, str, str | None]]:
    """Compute content-addressed cache targets `(ref, cache_path, sha256)` for a recipe's artifacts."""
    root = (
        er_root
        if er_root is not None
        else _provision_attr(
            "ER_ROOT", os.environ.get("ER_HOME", os.path.join(os.path.expanduser("~"), ".engine-room"))
        )
    )
    cache = os.path.join(root, "artifact-cache")
    out: list[tuple[str, str, str | None]] = []
    for a in recipe.artifacts:
        if isinstance(a.sha256, str) and _SHA256_RE.fullmatch(a.sha256):
            key = a.sha256.lower()[:16]
        else:
            key = hashlib.sha256(a.ref.encode("utf-8")).hexdigest()[:16]
        out.append((a.ref, os.path.join(cache, key), a.sha256))
    return out


def sha256_file(path: str) -> str:
    """Full sha256 of a file, read in chunks (no whole-file slurp), handle context-managed."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class HttpsOnlyRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Redirect handler that refuses any redirect downgrading away from https://."""

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        target = urllib.parse.urljoin(req.full_url, newurl)
        parsed = urllib.parse.urlparse(target)
        if parsed.scheme.lower() not in _ALLOWED_DOWNLOAD_SCHEMES or not parsed.netloc:
            raise RuntimeError(f"ANDON: refusing artifact redirect to disallowed URL (https:// required): {target!r}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open_https_url(ref: str, timeout: float) -> Any:
    """Open an https:// URL while blocking HTTPS -> non-HTTPS redirects."""
    if urllib.request.urlopen is _STDLIB_URLOPEN:
        opener = urllib.request.build_opener(HttpsOnlyRedirectHandler())
        resp = opener.open(ref, timeout=timeout)
    else:
        resp = urllib.request.urlopen(ref, timeout=timeout)
    geturl = getattr(resp, "geturl", None)
    if callable(geturl):
        final_url = geturl()
        if isinstance(final_url, str) and final_url:
            final_parsed = urllib.parse.urlparse(final_url)
            if final_parsed.scheme.lower() not in _ALLOWED_DOWNLOAD_SCHEMES or not final_parsed.netloc:
                close = getattr(resp, "close", None)
                if close:
                    close()
                raise RuntimeError(
                    f"ANDON: refusing artifact redirect to disallowed URL (https:// required): {final_url!r}"
                )
    return resp


def download_artifact(ref: str, dest: str, sha: str | None) -> str:
    """Atomically vendor `ref` to `dest`, content-addressed. Returns the full sha256.

    Enforces an explicit https:// scheme allowlist (including across HTTP redirects), bounded
    request timeout, and maximum download byte cap. Streams into a per-call unique `.part` temp
    file so concurrent downloads never race on a shared partial path, verifies the full sha (when
    present), syncs, and only THEN atomically os.replace()s to `dest`.
    """
    parsed = urllib.parse.urlparse(ref)
    if parsed.scheme.lower() not in _ALLOWED_DOWNLOAD_SCHEMES or not parsed.netloc:
        raise RuntimeError(f"ANDON: refusing artifact download with disallowed URL (https:// required): {ref!r}")
    expected_sha = normalize_sha256(sha)
    dest_dir = os.path.dirname(os.path.abspath(dest))
    os.makedirs(dest_dir, exist_ok=True)
    legacy_part = dest + ".part"
    if os.path.exists(dest):
        # Self-heal any stray legacy .part from an earlier crash without masking the cache hit.
        try:
            if os.path.exists(legacy_part):
                os.remove(legacy_part)
        except OSError:
            pass
        h = sha256_file(dest)
        if expected_sha is not None and h != expected_sha:
            raise RuntimeError(f"sha256 mismatch on cached artifact: got {h} expected {expected_sha}")
        return h

    timeout = _provision_attr("_DOWNLOAD_TIMEOUT", _DOWNLOAD_TIMEOUT)
    max_bytes = _provision_attr("_MAX_DOWNLOAD_BYTES", _MAX_DOWNLOAD_BYTES)
    fd, part = tempfile.mkstemp(
        prefix=f".{os.path.basename(dest)}.{os.getpid()}.{threading.get_ident()}.",
        suffix=".part",
        dir=dest_dir,
    )
    fd_owned = True
    try:
        resp = _open_https_url(ref, timeout=timeout)
        try:
            headers = getattr(resp, "headers", None)
            if headers is not None and hasattr(headers, "get"):
                cl = headers.get("Content-Length")
                if cl is not None:
                    try:
                        if int(cl) > max_bytes:
                            raise RuntimeError(
                                f"ANDON: artifact Content-Length {cl} exceeds max size limit ({max_bytes} bytes): {ref}"
                            )
                    except ValueError:
                        pass
            hasher = hashlib.sha256()
            total = 0
            fd_owned = False
            with os.fdopen(fd, "wb") as f:
                while True:
                    chunk = resp.read(_DOWNLOAD_CHUNK_BYTES)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        raise RuntimeError(
                            f"ANDON: artifact download exceeded max size limit ({max_bytes} bytes): {ref}"
                        )
                    hasher.update(chunk)
                    f.write(chunk)
                f.flush()
                os.fsync(f.fileno())
        finally:
            close = getattr(resp, "close", None)
            if close:
                close()
        h = hasher.hexdigest()
        if expected_sha is not None and h != expected_sha:
            raise RuntimeError(f"sha256 mismatch: got {h} expected {expected_sha}")
        try:
            os.replace(part, dest)  # only a fully-fetched, sha-verified body becomes the cache entry
        except PermissionError:
            # Concurrent Windows writer may have just promoted the identical content-addressed file.
            if os.path.exists(dest) and sha256_file(dest) == h:
                try:
                    os.unlink(part)
                except OSError:
                    pass
                return h
            raise
        return h
    except BaseException:
        if fd_owned:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            if os.path.exists(part):
                os.remove(part)
        except OSError:
            pass
        raise


def select_baseline(recipe: Recipe, model: str | None) -> Baseline | None:
    """EXTERNAL_VERIFIER gate input: pick the baseline to judge against.

    Select by (axis AND model) when a model is given — comparing tok/s against an arbitrary
    OTHER model's number is not a verdict, it's noise (PROVISION-A-005). When no model is
    given (or the running model has no recorded baseline) we cannot honestly threshold, so we
    return None == record-only. The lone exception: a single model-independent baseline (model
    is NULL) on the axis can match regardless of the running model.
    """
    axis = recipe.axis or "tok_s"
    on_axis = [b for b in recipe.baselines if b.axis == axis]
    if not on_axis:
        return None
    indep = [b for b in on_axis if b.model in (None, "")]
    if model is not None:
        exact = [b for b in on_axis if b.model == model]
        if exact:
            return exact[0]
        if len(indep) == 1:
            return indep[0]
        return None
    if len(indep) == 1:
        return indep[0]
    if len(on_axis) == 1:
        return on_axis[0]
    return None


def verdict(measured: float, baseline: Baseline | None) -> tuple[bool, str]:
    """Judge a measurement against a baseline, honoring bound direction (PROVISION-A-005):
    'lower' axes (tok/s, higher-is-better) PASS on measured >= value; 'upper' axes
    (s/img, lower-is-better) PASS on measured <= value. No baseline -> record-only (never halts)."""
    if baseline is None:
        return True, "record-only (no model-keyed baseline)"
    val = baseline.value or 0
    bound = (baseline.bound or "lower").lower()
    if bound == "upper":
        ok = measured <= val
        return ok, ("PASS" if ok else f"ABOVE ceiling {val} {baseline.unit or ''}".rstrip())
    ok = measured >= val
    return ok, ("PASS" if ok else f"BELOW baseline {val} {baseline.unit or ''}".rstrip())


def vram_verdict(sample: float | None, ceiling: float | None) -> tuple[str, str]:
    """Pure VRAM-ceiling decision (EXTERNAL_VERIFIER measure gate — PROVISION-A-005 / IF-7).

    Returns (verdict, msg) where verdict is one of:
      'halt' -> sample is a real number AND breaches the ceiling. run() raises ANDON.
      'warn' -> sample is None (could not sample). Absence of evidence is NOT a pass.
      'ok'   -> sample is a real number AND is at/under the ceiling, OR ceiling is None.
    """
    if sample is None:
        return "warn", "could not sample VRAM (nvidia-smi unavailable) — ceiling unverified"
    if ceiling is not None and sample > ceiling:
        return "halt", f"peak VRAM {sample} GB breached the {ceiling} GB ceiling"
    return "ok", f"peak VRAM {sample} GB <= {ceiling} GB ceiling"


def sample_vram_gb() -> float | None:
    """Peak VRAM-used sample via nvidia-smi (read-only). Returns GB, or None if unavailable."""
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    try:
        q = subprocess.run(
            [exe, "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if q.returncode != 0:
            _LOG.warning("nvidia-smi VRAM probe exited with rc=%s", q.returncode)
            return None
        if q.stdout.strip():
            mib = float(q.stdout.strip().splitlines()[0].strip())
            return round(mib / 1024, 1)
    except Exception as ex:
        _LOG.warning("nvidia-smi VRAM probe failed: %s", ex)
        return None
    return None

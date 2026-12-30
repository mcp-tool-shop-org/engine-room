"""Atheris fuzz target for engine-room parsers, evaluators, and archive guards."""

from __future__ import annotations

import io
import os
import sys
import tempfile
import zipfile

try:
    import atheris
except ImportError:
    atheris = None  # Allows running TestOneInput corpus tests without libFuzzer installed.

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from executor import providers, provision, recipes, resolve, rig  # noqa: E402
from executor.recipes import Baseline, Constraint, Recipe  # noqa: E402


def _fuzz_rig() -> rig.Rig:
    return rig.Rig(
        gpu="NVIDIA GeForce RTX 5090",
        vram_gb=31.8,
        sm="sm_120",
        driver="610.47",
        cuda_runtime="13.3",
        cuda_toolkit=None,
        os_surface="windows",
        wsl2_version="2.7.3.0",
    )


def TestOneInput(data: bytes) -> None:
    """Fuzz all untrusted input parsers and constraint/archive evaluators."""
    text = data.decode("utf-8", errors="replace")

    # 1. Rig parsers (nvidia-smi CSV/XML, CUDA header, WSL2 UTF-16/UTF-8, GPU SM table)
    rig._parse_smi_query(text)
    rig._parse_smi_xml(text)
    rig._parse_cuda_runtime(text)
    rig._parse_wsl2_version(data)
    rig._parse_wsl2_version(text)
    rig._sm_for(text)

    # 2. Slug validation, version / constraint / baseline evaluators
    try:
        safe_slug = recipes.validate_slug(text[:32])
    except RuntimeError:
        safe_slug = "fuzz"
    resolve._ver(text)
    resolve._sm_num(text)
    sample_rig = _fuzz_rig()
    for ctype in ("capability", "conflicts_when", "defect_floor", "abi_equal", "requires_when", text[:24]):
        c = Constraint(ctype=ctype, expr=text, reason=text[:64])
        resolve._eval_constraint(c, sample_rig)

    recipe = Recipe(
        slug=safe_slug,
        name=text[:64] or "fuzz",
        kind="launchable-server",
        backend="native-win-compile",
        axis="tok_s",
        engine_slug=None,
        lane=None,
        summary=None,
        body=None,
        verified=1,
        executable=1,
        baselines=[
            Baseline(model=text[:24] or None, axis="tok_s", bound="lower", value=100.0, unit="tok/s", compat_band=None)
        ],
        constraints=[Constraint(ctype="capability", expr=text[:64], reason=None)],
    )
    resolve.resolve(recipe, sample_rig)
    provision._select_baseline(recipe, text[:24] if data and data[0] % 2 else None)
    provision._verdict(float(len(data)), recipe.baselines[0] if data and data[0] % 3 else None)
    provision._vram_verdict(float(len(data) % 64), 32.0 if data and data[0] % 2 else None)
    providers._first_chars(data, len(data) % 256)

    # 3. Safe zip archive validation against arbitrary filenames/bytes
    if len(data) >= 2:
        entry_name = text[:80].replace("\x00", "") or "file.txt"
        buf = io.BytesIO()
        try:
            with zipfile.ZipFile(buf, "w") as zf:
                zf.writestr(entry_name, b"payload")
        except (ValueError, OSError):
            return
        buf.seek(0)
        with tempfile.TemporaryDirectory(prefix="er-fuzz-") as td:
            zpath = os.path.join(td, "in.zip")
            dest = os.path.join(td, "out")
            os.makedirs(dest, exist_ok=True)
            with open(zpath, "wb") as f:
                f.write(buf.getvalue())
            try:
                providers._safe_extract_zip(zpath, dest)
            except (RuntimeError, OSError, zipfile.BadZipFile):
                pass


def main() -> None:
    if atheris is None:
        raise SystemExit("atheris is not installed; run tests/test_fuzz_corpus.py for deterministic regression checks")
    atheris.Setup(sys.argv, TestOneInput)
    atheris.Fuzz()


if __name__ == "__main__":
    main()

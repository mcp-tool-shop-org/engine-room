"""Deterministic corpus and security regression tests for engine-room fuzz targets."""
from __future__ import annotations

import hashlib
import os
import random
import tempfile
import unittest
import zipfile

from fuzz.fuzz_engine_room import TestOneInput
from executor import providers, provision, recipes
from tests._fixtures import build_min_db


class TestFuzzCorpus(unittest.TestCase):
    """Replay adversarial and randomized inputs through the Atheris target."""

    def test_adversarial_corpus_never_crashes(self):
        corpus = [
            b"",
            b"\x00\xff\xfe\xfd",
            b"NVIDIA RTX 5000, Ada Generation, 32760, 580.00",
            b"NVIDIA X, [N/A], 580.00",
            b",,,",
            b"CUDA UMD Version: 13.3\nCUDA Version: 12.8",
            "WSL version: 2.7.3.0\n".encode("utf-16-le"),
            b"WSL version: 2.5.0.0\xff\x00",
            b"gpu_arch>=sm_120",
            b"gpu_arch>=sm_",
            b"cuda_toolkit>=13.0",
            b"wsl2>=2.7.0",
            b"../../etc/passwd",
            b"..\\..\\Windows\\System32\\evil.dll",
            b"C:\\absolute\\path.exe",
            b"/etc/shadow",
        ]
        for payload in corpus:
            TestOneInput(payload)

    def test_seeded_random_corpus_never_crashes(self):
        rng = random.Random(20261208)
        for _ in range(250):
            size = rng.randint(0, 192)
            TestOneInput(rng.randbytes(size))


class TestSecurityAndResourceFixes(unittest.TestCase):
    """Verify real security and resource-leak fixes uncovered during hardening."""

    def test_safe_extract_zip_blocks_traversal_and_symlinks(self):
        with tempfile.TemporaryDirectory(prefix="er-zip-") as td:
            dest = os.path.join(td, "inst")
            os.makedirs(dest, exist_ok=True)

            bad_trav = os.path.join(td, "trav.zip")
            with zipfile.ZipFile(bad_trav, "w") as z:
                z.writestr("../escape.txt", b"pwned")
            with self.assertRaises(RuntimeError) as cm:
                providers._safe_extract_zip(bad_trav, dest)
            self.assertIn("traversal", str(cm.exception).lower())
            self.assertFalse(os.path.exists(os.path.join(td, "escape.txt")))

            bad_abs = os.path.join(td, "abs.zip")
            with zipfile.ZipFile(bad_abs, "w") as z:
                z.writestr("/tmp/abs.txt", b"pwned")
            with self.assertRaises(RuntimeError) as cm2:
                providers._safe_extract_zip(bad_abs, dest)
            self.assertIn("absolute", str(cm2.exception).lower())

            bad_link = os.path.join(td, "link.zip")
            with zipfile.ZipFile(bad_link, "w") as z:
                zi = zipfile.ZipInfo("sym")
                zi.create_system = 3  # Unix
                zi.external_attr = (0o120777 << 16)
                z.writestr(zi, b"/etc/passwd")
            with self.assertRaises(RuntimeError) as cm3:
                providers._safe_extract_zip(bad_link, dest)
            self.assertIn("symlink", str(cm3.exception).lower())

            for idx, bad_name in enumerate(("evil\nfile.txt", "evil\rfile.txt")):
                bad_ctrl = os.path.join(td, f"ctrl-{idx}.zip")
                with zipfile.ZipFile(bad_ctrl, "w") as z:
                    z.writestr(bad_name, b"pwned")
                with self.assertRaises(RuntimeError) as cm4:
                    providers._safe_extract_zip(bad_ctrl, dest)
                self.assertIn("control character", str(cm4.exception).lower())

            # CPython's ZipInfo.__init__ truncates NUL bytes on read, so exercise the NUL guard
            # directly via an archive entry whose filename carries an embedded NUL byte.
            bad_nul = os.path.join(td, "ctrl-nul.zip")
            with zipfile.ZipFile(bad_nul, "w") as z:
                z.writestr("placeholder.txt", b"pwned")
            orig_infolist = zipfile.ZipFile.infolist

            def fake_infolist(zf_self):
                infos = orig_infolist(zf_self)
                infos[0].filename = "evil\x00file.txt"
                return infos

            zipfile.ZipFile.infolist = fake_infolist
            try:
                with self.assertRaises(RuntimeError) as cm5:
                    providers._safe_extract_zip(bad_nul, dest)
                self.assertIn("control character", str(cm5.exception).lower())
            finally:
                zipfile.ZipFile.infolist = orig_infolist

    def test_download_cache_hit_verifies_expected_sha(self):
        with tempfile.TemporaryDirectory(prefix="er-cache-") as td:
            saved_root, saved_ledger = provision.ER_ROOT, provision.LEDGER
            provision.ER_ROOT = td
            provision.LEDGER = os.path.join(td, "ledger.json")
            try:
                dest = os.path.join(td, "cache", "item.zip")
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with open(dest, "wb") as f:
                    f.write(b"tampered-bytes")
                wrong_sha = hashlib.sha256(b"expected-bytes").hexdigest()
                with self.assertRaises(RuntimeError) as cm:
                    provision._download("https://example.invalid/item.zip", dest, wrong_sha)
                self.assertIn("sha256 mismatch", str(cm.exception).lower())
            finally:
                provision.ER_ROOT = saved_root
                provision.LEDGER = saved_ledger

    def test_recipes_load_closes_sqlite_connection(self):
        with tempfile.TemporaryDirectory(prefix="er-db-") as td:
            db = build_min_db(os.path.join(td, "min.db"))
            rec = recipes.load_recipe("llama-main", db)
            self.assertIsNotNone(rec)
            # On Windows an open sqlite handle prevents removing the DB file; verify clean unlink.
            os.remove(db)
            self.assertFalse(os.path.exists(db))

"""Compare the optional C++ builder against the Python index format."""
import filecmp
from importlib.util import find_spec
from pathlib import Path
from random import Random
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import get_ident
import unittest
from unittest.mock import patch

from fastdict import FastDict, build


class BackendTests(unittest.TestCase):
    def test_fallback_and_explicit_requirement(self):
        with TemporaryDirectory() as tmp, patch.dict(sys.modules, {"_fastdict_native": None}):
            idx = Path(tmp) / "fallback.idx"
            build(idx, ["水", "H₂O"], threads=4)
            with FastDict(idx) as db:
                self.assertEqual(db.exact("水").key, "水")
            with self.assertRaisesRegex(RuntimeError, r"C\+\+"):
                build(idx, ["x"], backend="cpp", replace=True)
            with FastDict(idx) as db:
                self.assertEqual(len(db), 2)

    def test_bad_options(self):
        with TemporaryDirectory() as tmp:
            for options in [dict(threads=t) for t in (-1, 65, 1.5, True)] + [dict(backend="other")]:
                with self.subTest(options=options), self.assertRaises(ValueError):
                    build(Path(tmp) / "bad.idx", ["x"], **options)


@unittest.skipUnless(find_spec("_fastdict_native"), "C++ extension not built")
class NativeBuildTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.ref = self.root / "reference.idx"
        self.native = self.root / "词典.idx"

    def compare(self, rows, *, threads=(1, 4), **options):
        count = build(self.ref, iter(rows), backend="python", replace=True, **options)
        for n in threads:
            with self.subTest(threads=n):
                got = build(self.native, iter(rows), backend="cpp", threads=n,
                            replace=True, **options)
                self.assertEqual(got, count)
                self.assertTrue(filecmp.cmp(self.ref, self.native, shallow=False))

    def test_unicode_and_width_boundaries(self):
        rng = Random(901)
        rows = ["", "\r\n", " ", "Straße\tfirst", "STRASSE\tsecond", "cafe\u0301",
                "Café", "İ", "Σς", "ﬃ", "👩\u200d🔬", "𠀀", "\0x\t\0", "x\0\t",
                "字" * 90, "甲乙" * 36, "bad\ud800", "key\t\udc00", "键\t值\t2\r\n"]
        for width in (3, 4, 9, 64):
            # Unique code points exercise the maximum number of deletion pairs.
            edges = ["".join(chr(0x10000 + i) for i in range(n))
                     for n in (width - 1, width, width + 1)]
            mixed = ["".join(rng.choices("aßAÉ\0甲🦊\u0301", k=rng.randint(1, 16)))
                     for _ in range(48)]
            for k, fold in ((1, False), (2, True)):
                with self.subTest(width=width, max_edits=k, fold=fold):
                    self.compare(rows + edges + mixed, width=width, max_edits=k,
                                 fold=fold, skip_invalid=True)
        with FastDict(self.native) as db:
            self.assertEqual([h.value for h in db.find("strasse", 0)], ["first", "second"])
            self.assertEqual(db.exact("\0x").value, "\0")

    def test_empty(self):
        self.compare([], threads=(0, 1, 2))

    def test_large_shards_and_default_backend(self):
        # Each repeated posting spans multiple batches and the radix-sort threshold.
        rows = [f"成分🧪\t{i}" for i in range(12_000)]
        build(self.ref, rows, backend="python")
        with patch("fastdict._python_generate", side_effect=AssertionError):
            build(self.native, rows, threads=4)
        self.assertTrue(filecmp.cmp(self.ref, self.native, shallow=False))

    def test_worker_error_is_not_silently_retried(self):
        build(self.native, ["old"], backend="python")
        old = self.native.read_bytes()
        with patch("_fastdict_native.generate", side_effect=RuntimeError("worker failed")):
            with self.assertRaisesRegex(RuntimeError, "worker failed"):
                build(self.native, ["new"] * 12_000, threads=3, replace=True)
        self.assertEqual(self.native.read_bytes(), old)
        self.assertEqual(list(self.root.iterdir()), [self.native])

    def test_streaming_order_and_progress(self):
        caller = get_ident()
        events = []

        def report(stage, done, total):
            self.assertEqual(get_ident(), caller)
            events.append((stage, done, total))

        def rows():
            for i in range(20_003):
                key = "重複" if i % 5000 == 0 else f"词{i:05d}🙂"
                yield f"{key}\t{i}"

        count = build(self.ref, rows(), backend="python")
        for threads in (1, 4):
            events.clear()
            self.assertEqual(build(self.native, rows(), backend="cpp", threads=threads,
                                   progress=report, replace=True), count)
            self.assertTrue(filecmp.cmp(self.ref, self.native, shallow=False))
            self.assertEqual(events, sorted(events))
            self.assertIn(("index", count, None), events)
            stage, done, total = events[-1]
            self.assertEqual((stage, done), ("pack", total))
            self.assertGreater(total, count)
            with FastDict(self.native) as db:
                self.assertEqual([h.value for h in db.find("重複", 0)],
                                 ["0", "5000", "10000", "15000", "20000"])

    def test_failed_rebuild_preserves_previous_index(self):
        build(self.native, ["old"], backend="python")
        old = self.native.read_bytes()

        def cancel(stage, done, total):
            if stage == "pack":
                raise RuntimeError("stop")

        for rows, error, callback in [(["x", "\tmissing key"], ValueError, None),
                                      (["x", "\ud800"], UnicodeEncodeError, None),
                                      (["x"] * 4097, RuntimeError, cancel)]:
            with self.assertRaises(error):
                build(self.native, rows, backend="cpp", threads=3, replace=True,
                      progress=callback)
            self.assertEqual(self.native.read_bytes(), old)
            self.assertEqual(list(self.root.iterdir()), [self.native])

    def test_cli_decode_and_skip(self):
        source = self.root / "词表.tsv"
        source.write_bytes(b"pi\xf1ata\t1\r\nbad\x81key\ncaf\xe9\t2")
        script = Path(__file__).with_name("fastdict.py")
        cmd = [sys.executable, "-X", "utf8", script, "build", source, self.native,
               "--backend", "cpp", "--threads", "3", "--encoding", "cp1252",
               "--skip-invalid", "--quiet"]
        proc = subprocess.run(cmd, capture_output=True, encoding="utf-8")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("跳过 1", proc.stdout)
        build(self.ref, ["piñata\t1", "café\t2"], backend="python")
        self.assertTrue(filecmp.cmp(self.ref, self.native, shallow=False))


if __name__ == "__main__":
    unittest.main()

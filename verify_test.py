"""Cross-check the index against a full, unpruned OSA distance matrix."""
from itertools import product
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
import json
import subprocess
import sys
import unittest

from fastdict import FastDict, build, read_words


def osa(a, b):
    d = [list(range(len(b) + 1))]
    for i, x in enumerate(a, 1):
        d.append([i])
        for j, y in enumerate(b, 1):
            v = min(d[i-1][j] + 1, d[i][j-1] + 1, d[i-1][j-1] + (x != y))
            if i >= 2 and j >= 2 and a[i-2] == y and b[j-2] == x:
                v = min(v, d[i-2][j-2] + 1)
            d[i].append(v)
    return d[-1][-1]


class TestFastDict(unittest.TestCase):
    def index(self, lines, **options):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name) / "test.idx"
        build(path, lines, width=4, **options)
        return FastDict(path)

    def compare(self, words, queries, radius=2):
        lines = (f"{word}\t{i}" for i, word in enumerate(words))
        with self.index(lines, max_edits=radius) as db:
            for q in queries:
                ranked = sorted((osa(q, w), i, w) for i, w in enumerate(words))
                for k in range(radius + 1):
                    expected = [(d, w, str(i)) for d, i, w in ranked if d <= k]
                    for limit in (1, 5, len(words) + 1):
                        hits = db.find(q, max_edits=k, limit=limit)
                        actual = [(h.distance, h.key, h.value) for h in hits]
                        self.assertEqual(actual, expected[:limit], (q, k, limit))

    def test_exhaustive(self):
        words = ["".join(t) for n in range(1, 7) for t in product("甲乙", repeat=n)]
        Random(42).shuffle(words)
        self.compare(words, [""] + words)

    def test_boundary_swaps_and_edits(self):
        rng = Random(290)
        alphabet = "abc甲乙🦊"
        words = ["CA", "ABC", "abcdef", "abcdef", "a", "aaaaaa", "硫酸钠"]
        words += ["".join(rng.choices(alphabet, k=rng.randrange(1, 14))) for _ in range(36)]
        queries = ["ABC", "CA", "硫钠酸", "酸钠", "硫酸铵", "硫酸钠盐", "badcfe"]
        for word in words:
            for i in range(len(word) - 1):
                queries.append(word[:i] + word[i:i+2][::-1] + word[i+2:])
            q = word
            for _ in range(2):
                i = rng.randrange(len(q) + 1)
                before, after = q[:i], q[i:]
                c = rng.choice(alphabet)
                q = before + rng.choice((c + after, c + after[1:], after[1:]))
                queries.append(q)
        self.compare(words, queries)

    def test_radius_one(self):
        self.compare(["the", "teh", "then", "bat", "a", "乙"], ["", "teh", "ba", "甲"], 1)

    def test_exact_and_fold(self):
        with self.index(["Straße\tfirst", "STRASSE\tsecond", "Café", "中文"], fold=True) as db:
            self.assertEqual(db.exact("strasse").value, "first")
            self.assertEqual(db.exact("Cafe\u0301").key, "Café")
            self.assertIsNone(db.exact("中文").value)
            self.assertIsNone(db.exact("strase"))
            hits = db.find("strase", max_edits=1)
            self.assertEqual([(h.key, h.distance) for h in hits], [("Straße", 1), ("STRASSE", 1)])

    def test_progress_callback(self):
        for words in [[], ["chemistry", "苯甲酸", "piñata"]]:
            with self.subTest(words=words), TemporaryDirectory() as tmp:
                events = []
                path = Path(tmp) / "words.idx"
                build(path, iter(words), progress=lambda *event: events.append(event))
                self.assertIn(("index", len(words), None), events)
                self.assertEqual(events[-1][0], "pack")
                total = events[-1][2]
                self.assertEqual(events[-1][1], total)
                if words:
                    self.assertGreater(total, 0)
                else:
                    self.assertEqual(total, 0)
                for stage in ("index", "pack"):
                    counts = [done for name, done, _ in events if name == stage]
                    self.assertEqual(counts, sorted(counts))

    def test_skip_invalid_api(self):
        with TemporaryDirectory() as tmp:
            src, idx = Path(tmp) / "words.tsv", Path(tmp) / "words.idx"
            src.write_bytes("甲\nbad\t\udc00\n乙\n".encode("utf-16", "surrogatepass"))
            self.assertEqual(list(read_words(src, skip_invalid=True)), ["甲\n", "乙\n"])
            rows = ["good", "broken\t\ud800", "ok"]
            with self.assertRaises(UnicodeEncodeError):
                build(idx, rows)
            self.assertEqual(build(idx, rows, skip_invalid=True), 2)
            with FastDict(idx) as db:
                self.assertIsNone(db.exact("broken"))
                self.assertIsNotNone(db.exact("ok"))

    def test_preloaded_index_is_an_independent_snapshot(self):
        with TemporaryDirectory() as tmp:
            idx = Path(tmp) / "words.idx"
            build(idx, ["Straße\tfirst", "STRASSE\tsecond", "苯甲酸\tacid"], fold=True)
            with FastDict(idx) as disk:
                expected = disk.find("strase", 1)
            with FastDict(idx, preload=True) as ram:
                # A file-backed mmap can survive unlink on Unix. Modify a payload
                # in place first to verify that we really have an independent copy.
                offset = idx.read_bytes().index(b"first")
                with idx.open("r+b") as f:
                    f.seek(offset)
                    f.write(b"other")
                idx.unlink()
                self.assertEqual(ram.exact("strasse").value, "first")
                self.assertEqual(ram.find("strase", 1), expected)
                self.assertEqual(ram.find("苯酸", 1)[0].key, "苯甲酸")
            ram.close()

    def test_preloaded_word_stream(self):
        with TemporaryDirectory() as tmp:
            src = Path(tmp) / "words.tsv"
            src.write_bytes("甲\r\nbad\t\udc00\n乙".encode("utf-16", "surrogatepass"))
            self.assertEqual(list(read_words(src, preload=True, skip_invalid=True)), ["甲\n", "乙"])
            src.write_bytes(b"a\n" * 5000 + b"pi\xf1ata\n")
            with self.assertRaisesRegex(ValueError, "10002"):
                list(read_words(src, preload=True))
            rows = read_words(src, "cp1252", preload=True)
            self.assertEqual(next(rows), "a\n")
            src.unlink()
            self.assertEqual(list(rows)[-1], "piñata\n")

    def test_preload_interrupted_and_empty(self):
        with TemporaryDirectory() as tmp:
            src, idx = Path(tmp) / "empty.txt", Path(tmp) / "empty.idx"
            src.write_bytes(b"")
            build(idx, read_words(src, preload=True))
            events = []
            with FastDict(idx, preload=True, progress=lambda *e: events.append(e)) as db:
                self.assertEqual(db.find("anything"), [])
            size = idx.stat().st_size
            self.assertEqual(events[-1], (size, size))

            def interrupt(done, total):
                raise RuntimeError("cancelled")

            with self.assertRaisesRegex(RuntimeError, "cancelled"):
                FastDict(idx, preload=True, progress=interrupt)
            idx.unlink()

    def test_separate_scratch_directory(self):
        with TemporaryDirectory() as tmp, TemporaryDirectory() as scratch:
            idx = Path(tmp) / "terms.idx"
            build(idx, ["old"], temp_dir=scratch)

            def cancel(stage, done, total):
                if stage == "pack":
                    self.assertTrue(list(Path(scratch).glob(".fd-*/offsets")))
                    raise RuntimeError("stop")

            with self.assertRaisesRegex(RuntimeError, "stop"):
                build(idx, ["new"], temp_dir=scratch, replace=True, progress=cancel)
            self.assertEqual(list(Path(scratch).iterdir()), [])
            self.assertEqual(list(Path(tmp).iterdir()), [idx])
            with FastDict(idx, preload=True) as db:
                self.assertIsNotNone(db.exact("old"))

    def test_rebuild_and_values(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.idx"
            build(path, [])
            with self.assertRaises(FileExistsError):
                build(path, ["no overwrite"])
            with self.assertRaises(ValueError):
                build(path, ["ok", "\tbad"], replace=True)
            with FastDict(path) as db:
                self.assertEqual(len(db), 0)
                self.assertEqual(db.find(""), [])
            build(path, ["x\tfirst\tsecond", "word", "word\t"], replace=True)
            with FastDict(path) as db:
                self.assertEqual(db.exact("x").value, "first\tsecond")
                self.assertEqual([h.value for h in db.find("word", 0)], [None, ""])
                self.assertEqual(db.find("cat", 0), [])


class TestCLI(unittest.TestCase):
    def cli(self, *args, data=None):
        script = Path(__file__).with_name("fastdict.py")
        flags = ["-S"] if sys.flags.no_site else []
        proc = subprocess.run([sys.executable, *flags, "-X", "utf8", script, *args],
                              input=data, capture_output=True)
        proc.stdout = proc.stdout.decode("utf-8")
        proc.stderr = proc.stderr.decode("utf-8")
        return proc

    def test_preload_build_and_query(self):
        with TemporaryDirectory() as tmp:
            src, idx = Path(tmp) / "words.tsv", Path(tmp) / "words.idx"
            src.write_bytes(b"\xef\xbb\xbfchemistry\tone\r\nbad\xff\n" + "苯甲酸\ttwo\n".encode())
            built = self.cli("build", src, idx, "--preload", "--skip-invalid", "--temp-dir", tmp)
            self.assertEqual(built.returncode, 0, built.stderr)
            self.assertIn("跳过 1", built.stdout + built.stderr)
            reference = Path(tmp) / "reference.idx"
            build(reference, ["chemistry\tone", "苯甲酸\ttwo"])
            self.assertEqual(idx.read_bytes(), reference.read_bytes())
            data = "chemsitry\n苯酸\n".encode()
            got = self.cli("query", idx, "--preload", "-n", "1", data=data)
            self.assertEqual(got.returncode, 0, got.stderr)
            self.assertEqual(got.stdout, self.cli("query", idx, "-n", "1", data=data).stdout)
            self.assertEqual([json.loads(x)["hits"][0]["value"] for x in got.stdout.splitlines()],
                             ["one", "two"])

    def test_progress_and_quiet(self):
        with TemporaryDirectory() as tmp:
            src = Path(tmp) / "words.tsv"
            idx, quiet_idx = Path(tmp) / "words.idx", Path(tmp) / "quiet.idx"
            src.write_text("chemistry\t化学\n苯甲酸\tbenzoic acid\n", encoding="utf-8")
            normal = self.cli("build", src, idx)
            self.assertEqual(normal.returncode, 0, normal.stderr)
            self.assertIn("1/2", normal.stderr)
            self.assertIn("2/2", normal.stderr)
            self.assertRegex(normal.stderr, r"100(?:\.0+)?%")
            quiet = self.cli("build", src, quiet_idx, "--quiet")
            self.assertEqual(quiet.returncode, 0, quiet.stderr)
            self.assertEqual(quiet.stderr, "")
            self.assertTrue(normal.stdout.strip())
            self.assertEqual(quiet.stdout, normal.stdout)
            self.assertEqual(idx.read_bytes(), quiet_idx.read_bytes())

    def test_source_encodings(self):
        for codec, key, value in [("cp1252", "piñata", "café €"),
                                  ("gb18030", "苯甲酸", "白色晶体"),
                                  ("utf-8-sig", "café", "咖啡"),
                                  ("utf-16", "benzene", "苯"),
                                  ("utf-32", "甲", "乙")]:
            with self.subTest(codec=codec), TemporaryDirectory() as tmp:
                src, idx = Path(tmp) / "words.tsv", Path(tmp) / "words.idx"
                src.write_bytes(f"{key}\t{value}\r\n".encode(codec))
                flags = [] if codec.startswith("utf-") else ["--encoding", codec]
                built = self.cli("build", src, idx, *flags)
                self.assertEqual(built.returncode, 0, built.stderr)
                result = self.cli("query", idx, key, "-k", "0")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout)["hits"],
                                 [{"key": key, "value": value, "distance": 0}])
                if flags:
                    piped = self.cli("query", idx, "-k", "0", *flags,
                                     data=(key + "\n").encode(codec))
                    self.assertEqual(piped.stdout, result.stdout, piped.stderr)

    def test_skip_invalid_rows(self):
        with TemporaryDirectory() as tmp:
            src, idx = Path(tmp) / "words.tsv", Path(tmp) / "words.idx"
            # Put a broken sequence across the 8 KiB decoder boundary.
            prefix = b"before\r\nbad-value\t".ljust(8191, b"x")
            src.write_bytes(prefix + b"\xf1x\xff\r\nbad\x80key\n" +
                            "valid\ufffd\t\ufffd\nafter".encode())
            result = self.cli("build", src, idx, "--skip-invalid", "--quiet")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("跳过 2", result.stdout + result.stderr)
            with FastDict(idx) as db:
                self.assertEqual(len(db), 3)
                self.assertIsNotNone(db.exact("before"))
                self.assertEqual(db.exact("valid\ufffd").value, "\ufffd")
                self.assertIsNotNone(db.exact("after"))

            piped = self.cli("query", idx, "--skip-invalid", "-k", "0",
                             data=b"before\nbroken\xff\nafter\n")
            self.assertEqual(piped.returncode, 0, piped.stderr)
            self.assertIn("跳过 1", piped.stderr)
            self.assertEqual([json.loads(line)["query"] for line in piped.stdout.splitlines()],
                             ["before", "after"])
            src.write_bytes(b"bad\xff\n\n\tno-key\n")
            fmt = self.cli("build", src, idx, "--replace", "--skip-invalid")
            self.assertNotEqual(fmt.returncode, 0)
            self.assertIn("第 3 行", fmt.stderr)
            with FastDict(idx) as db:
                self.assertEqual(len(db), 3)

    def test_invalid_utf8(self):
        with TemporaryDirectory() as tmp:
            src, idx = Path(tmp) / "words.tsv", Path(tmp) / "words.idx"
            src.write_bytes(b"word\t" + b"x" * 915 + b"\npi\xf1ata\n")  # 0xf1 at offset 923
            result = self.cli("build", src, idx)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("2/2", result.stderr)
            self.assertEqual(result.stdout, "")
            self.assertIn("--encoding", result.stderr)
            self.assertIn("923", result.stderr)
            self.assertIn("0xf1", result.stderr)
            self.assertNotIn("Traceback", result.stderr)
            self.assertFalse(idx.exists())
            good = self.cli("build", src, idx, "--encoding", "cp1252")
            self.assertEqual(good.returncode, 0, good.stderr)
            src.write_bytes(b"a\n" * 5000 + b"pi\xf1ata\n")
            rebuild = self.cli("build", src, idx, "--replace")
            self.assertIn("10002", rebuild.stderr)
            with FastDict(idx) as db:
                self.assertIsNotNone(db.exact("piñata"))
                self.assertIsNotNone(db.exact("word"))


if __name__ == "__main__":
    unittest.main()

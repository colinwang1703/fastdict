"""Checks for the human and machine-readable command-line modes."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastdict import build, main


class TestCommandLine(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.index = Path(tmp.name) / "demo.idx"
        cls.key = "raw\x1b[31m"
        cls.value = "value\x1b[2J\a"
        build(cls.index, ["chemistry\t化学", "苯甲酸\tbenzoic acid", "/quit\tliteral",
                          f"{cls.key}\t{cls.value}"], max_edits=1, backend="python")

    def cli(self, *args, data="", status=0):
        script = Path(__file__).with_name("fastdict.py")
        flags = ["-S"] if sys.flags.no_site else []
        proc = subprocess.run([sys.executable, *flags, "-X", "utf8", script, *args],
                              input=data, encoding="utf-8", capture_output=True, timeout=15)
        self.assertEqual(proc.returncode, status, proc.stderr)
        self.assertNotIn("\x1b", proc.stdout + proc.stderr)
        return proc.stdout

    def test_help_and_info(self):
        help_text = self.cli()
        for command in ("build", "query", "info"):
            self.assertIn(command, help_text)
        info = self.cli("info", self.index)
        self.assertIn(self.index.name, info)
        self.assertRegex(info, r"(?<!\d)4(?!\d)")
        self.assertRegex(info, r"(?<!\d)1(?!\d)")

    def test_readable_results_and_miss(self):
        text = self.cli("query", self.index, "chemsitry", "苯酸", "--text")
        for item in ("chemistry", "化学", "苯甲酸", "benzoic acid"):
            self.assertIn(item, text)
        miss = self.cli("query", self.index, "unknown", "--text")
        self.assertIn("unknown", miss)
        self.assertNotIn("chemistry", miss)
        self.cli("query", self.index, "--text", "--json", status=2)

    def test_piped_commands_are_literal_and_json_is_lossless(self):
        data = f"/quit\n{self.key}\n"
        for flags in ([], ["--json"]):
            with self.subTest(flags=flags):
                output = self.cli("query", self.index, *flags, data=data)
                rows = [json.loads(line) for line in output.splitlines()]
                self.assertEqual(rows, [
                    {"query": key, "hits": [{"key": key, "value": value, "distance": 0}]}
                    for key, value in [("/quit", "literal"), (self.key, self.value)]
                ])

    def test_text_neutralizes_terminal_controls(self):
        text = self.cli("query", self.index, "--text", data=f"{self.key}\n")
        self.assertIn("raw", text)
        self.assertIn("value", text)
        self.assertNotIn("\a", text)

    def terminal(self, lines, *options):
        class Terminal(io.StringIO):
            def isatty(self):
                return True

        output = Terminal()
        argv = ["fastdict", "query", str(self.index), *options]
        with patch.multiple(sys, stdin=Terminal(lines), stdout=output, argv=argv), \
                patch.dict(os.environ, NO_COLOR="1", COLUMNS="32"):
            main()
        self.assertNotIn("\x1b", output.getvalue())
        return output.getvalue()

    def test_interactive_settings_and_literal_slash(self):
        output = self.terminal("chemsitry\n/k 2\n/k 0\n/k 1\n/n 1\n//quit\n/show 1\n/q\n苯酸\n")
        self.assertIn("chemistry", output)
        self.assertIn("没有匹配", output)
        self.assertEqual(output.count("literal"), 2)
        self.assertNotIn("benzoic acid", output)

    def test_json_disables_prompt_even_in_terminal(self):
        lines = self.terminal("/quit\n苯酸\n", "--json").splitlines()
        self.assertEqual([json.loads(line)["query"] for line in lines], ["/quit", "苯酸"])

    def test_live_requires_terminal(self):
        self.cli("live", self.index, status=2)


if __name__ == "__main__":
    unittest.main()

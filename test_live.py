"""Drive the optional full-screen interface without a real terminal."""
import unittest
from importlib.util import find_spec
from pathlib import Path
from threading import Event, Timer
from types import SimpleNamespace

from fastdict import Hit, _clean


@unittest.skipUnless(find_spec('prompt_toolkit'), 'live requires prompt_toolkit')
class TestLive(unittest.TestCase):
    def test_slow_lookup_and_detail(self):
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput
        from fastdict_live import run

        release = Event()
        calls = []

        class SlowIndex:
            fold = False
            max_edits = 2

            def __len__(self):
                return 2

            def find(self, word, radius, limit):
                calls.append((word, radius, limit))
                if word == 'old':
                    # Hold the first result until the newer input is visible.
                    pipe.send_text('\x15other\x15硫酸')
                    if not release.wait(5):
                        raise TimeoutError('typing blocked on lookup')
                    return [Hit('obsolete', None, 0)]
                return [Hit('硫酸铜', None, 1), Hit('硫酸钠', '长' * 60 + '完整', 1)]

        class Screen(DummyOutput):
            text = ''
            actions = [('钠', '\x1b[B\r'), ('完整', '\x03')]  # Down + Enter, Ctrl+C.

            def write(self, data):
                self.text += data

            def flush(self):
                if '硫酸' in self.text:
                    release.set()
                if self.actions and self.actions[0][0] in self.text:
                    pipe.send_text(self.actions.pop(0)[1])

        args = SimpleNamespace(index=Path('test.idx'), preload=False, max_edits=1, limit=2)
        screen = Screen()
        with create_pipe_input() as pipe, create_app_session(input=pipe, output=screen):
            pipe.send_text('old')
            timeout = Timer(8, pipe.send_text, args=('\x03',))
            timeout.start()
            try:
                run(SlowIndex(), args, color=False, clean=_clean)
            finally:
                timeout.cancel()
                timeout.join()
        self.assertEqual(calls, [('old', 1, 2), ('硫酸', 1, 2)])
        self.assertNotIn('obsolete', screen.text)
        self.assertIn('完整', screen.text)

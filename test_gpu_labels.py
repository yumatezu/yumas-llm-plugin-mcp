import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest

from gpu_labels import collect, format_processes, publish


class LabelTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cache = Path(folder.name) / 'names.json'

    def test_live_pid(self):
        pid = os.getpid()
        publish(f'GPU-a, {pid}\n', self.cache)
        result = format_processes(f'GPU-a, {pid}, 1590 MiB\nGPU-b, {pid}, 9436 MiB\n', self.cache)
        self.assertIn(Path('/proc/self/comm').read_text().strip(), result)
        self.assertEqual(result.count('[Not Found]'), 1)
        self.assertIn('9436 MiB', result)

    def test_missing_stale_or_invalid(self):
        for content in (None, '{', json.dumps([0, {'a/1': 'old'}]),
                        json.dumps([time.time(), {'a/1': 'bad,name'}])):
            if content:
                self.cache.write_text(content)
            self.assertIn('[Not Found]', format_processes('a, 1, 2 MiB', self.cache))

    def test_only_compute_pids(self):
        proc = self.cache.parent
        (proc / '1').mkdir()
        (proc / '1/comm').write_text('test,app\n')
        self.assertEqual(collect('a, 1\na, 2\na, ../1', proc), {'a/1': 'test_app'})
        self.assertEqual(len(format_processes('', self.cache).splitlines()), 1)

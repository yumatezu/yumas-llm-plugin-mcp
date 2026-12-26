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
        publish(f'GPU-a, {pid}\n', self.cache, proc=Path('/proc'))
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
        self.assertEqual(collect('a, 1\na, 2\na, ../1', proc), {'a/1': dict(name='test_app', user='', uid='', target='')})
        self.assertEqual(len(format_processes('', self.cache).splitlines()), 1)

    def test_entrypoints(self):
        from gpu_labels import entrypoint
        for argv, expected in [
            (['/env/bin/python3.10', '-u', '-X', 'dev', '/work/train.py', '--token', 'SECRET'], '/work/train.py'),
            (['python', '-m', 'pkg.train', 'SECRET'], 'python -m pkg.train'),
            (['python', '-m', 'uvicorn', 'server:app'], 'uvicorn server:app'),
            (['python3', '/env/bin/uvicorn', '--port', '80', 'api.main:app'], 'uvicorn api.main:app'),
            (['uvicorn', 'api:app', '--env-file', 'SECRET'], 'uvicorn api:app'),
            (['python', '-c', 'SECRET'], 'python -c'),
            (['python', '-cSECRET'], 'python -c'),
            (['python', '--token', 'SECRET.py'], ''),
            (['bash', '-c', 'SECRET.sh'], ''),
            (['node', './index.js'], './index.js'),
            (['other', 'SECRET.py'], ''),
            (['python', 'train.py\nSECRET'], ''),
            ([], ''),
        ]:
            with self.subTest(argv=argv):
                self.assertEqual(entrypoint(argv), expected)

    def test_effective_uid_and_output(self):
        proc = self.cache.parent
        d = proc / '23'
        d.mkdir()
        (d / 'comm').write_text('python\n')
        (d / 'status').write_text('Uid:\t1000\t1234\t1234\t1234\n')
        (d / 'cmdline').write_bytes(b'python\x00job.py\x00--token\x00SECRET\x00')
        passwd = proc / 'passwd'
        passwd.write_text('worker:x:1234:100::/home/worker:/bin/sh\n')
        data = collect('a, 23', proc, passwd)
        self.cache.write_text(json.dumps([time.time(), data]))
        self.assertNotIn('SECRET', self.cache.read_text())
        self.assertIn('worker,1234,job.py', format_processes('a, 23, 90 MiB', self.cache))
        passwd.unlink()
        (d / 'cmdline').unlink()
        self.assertEqual(collect('a, 23', proc, passwd)['a/23'],
                         dict(name='python', uid='1234', user='', target=''))

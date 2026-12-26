"""Exercise the server with disposable workspace and state paths."""
import asyncio
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
import importlib.util
import shutil
import sys
import json


class SimulationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        source = Path(__file__).with_name('server.py').read_text()
        source = source.replace("Path('/workspace')", repr_path(root / 'workspace'))
        source = source.replace("Path('/state')", repr_path(root / 'state'))
        self.assertNotIn("Path('/state')", source)
        module = root / 'isolated_server.py'
        module.write_text(source)
        spec = importlib.util.spec_from_file_location('isolated_server', module)
        self.server = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.server)
        self.case = self.server.ROOT / 'simulations' / 'demo'
        self.case.mkdir(parents=True)
        (self.case / 'config.json').write_text('{"value": 9}')
        (self.case / 'simulate.py').write_text(
            "from pathlib import Path\nimport json\n"
            "value = json.loads(Path('config.json').read_text())['value']\n"
            "Path('output/value.txt').write_text(str(value ** 2))\nprint('done')\n")

    def test_run(self):
        s = self.server
        tools = {t.name for t in asyncio.run(s.mcp.list_tools())}
        self.assertTrue({'list_simulations', 'validate_simulation', 'submit_simulation',
                         'get_simulation_status', 'get_service_logs', 'get_engineering_status'} <= tools)
        self.assertEqual(s.list_simulations(), ['demo'])
        self.assertEqual(len(s.validate_simulation('demo')['sha256']), 2)
        with patch.object(shutil, 'disk_usage', return_value=shutil._ntuple_diskusage(10**11, 0, 10**11)):
            jid = s.submit_simulation('demo')['job_id']
        (self.case / 'config.json').write_text('{}')
        for _ in range(200):
            status = s.get_simulation_status(jid)
            if status['job']['state'] != 'running':
                break
            time.sleep(0.025)
        self.assertEqual(status['job']['state'], 'completed')
        self.assertEqual(status['files'], ['value.txt'])
        self.assertEqual((s.ROOT / status['output_dir'] / 'value.txt').read_text(), '81')
        self.assertIn('done', s.get_job_results(jid)['output_tail'])

    def test_engineering_runtime(self):
        s = self.server
        manifest = self.case / 'manifest.json'
        manifest.write_text(json.dumps({'status': 'passed', 'checks': {}}))
        original = self.case / 'simulate.py'
        original.write_text("import os, sys\nfrom pathlib import Path\n"
                           "Path('output/value.txt').write_text(sys.executable)\n"
                           "assert os.environ.get('CUDA_VISIBLE_DEVICES') == ''\n"
                           "assert os.environ.get('MPLBACKEND') == 'Agg'\n")
        with patch.object(s, 'ENGINEERING_PYTHON', Path(sys.executable)), \
             patch.object(s, 'ENGINEERING_MANIFEST', manifest), \
             patch.object(s, 'CADQUERY_PYTHON', Path(sys.executable)), \
             patch.object(s, 'CADQUERY_MANIFEST', manifest), \
             patch.object(shutil, 'disk_usage', return_value=shutil._ntuple_diskusage(10**11, 0, 10**11)):
            self.assertTrue(s.get_engineering_status()['available'])
            for runtime in ('engineering', 'cadquery'):
                with self.subTest(runtime=runtime):
                    self.assertTrue(s.get_engineering_status()['runtimes'][runtime]['available'])
                    with self.assertRaisesRegex(ValueError, 'CPU-only'):
                        s.submit_simulation('demo', gpu='0', runtime=runtime)
                    result = s.submit_simulation('demo', runtime=runtime)
                    self.assertEqual(result['runtime'], runtime)
                    jid = result['job_id']
                    for _ in range(200):
                        status = s.get_simulation_status(jid)
                        if status['job']['state'] != 'running':
                            break
                        time.sleep(0.025)
                    self.assertEqual(status['job']['state'], 'completed')
                    output = s.ROOT / status['output_dir']
                    self.assertEqual((output / 'value.txt').read_text(), sys.executable)
                    self.assertEqual(json.loads((output.parent / 'runtime.json').read_text())['runtime'], runtime)
        with patch.object(s, 'ENGINEERING_PYTHON', self.case / 'missing'):
            self.assertFalse(s.get_engineering_status()['available'])
            with self.assertRaisesRegex(ValueError, 'not installed'):
                s.submit_simulation('demo', runtime='engineering')
        with self.assertRaisesRegex(ValueError, 'Runtime must be'):
            s.submit_simulation('demo', runtime='arbitrary')

    def test_rejections(self):
        s = self.server
        for name in ('../demo', '/tmp', 'missing'):
            with self.assertRaises(ValueError):
                s.submit_simulation(name)
        with self.assertRaises(ValueError):
            s.submit_simulation('demo', gpu='9')
        (s.STATE / 'update-request.json').touch()
        with self.assertRaisesRegex(ValueError, 'Update pending'):
            s.submit_simulation('demo')
        config = self.case / 'config.json'
        config.write_text('[]')
        with self.assertRaises(ValueError):
            s.validate_simulation('demo')
        config.unlink()
        config.symlink_to(self.case / 'simulate.py')
        with self.assertRaises(ValueError):
            s.validate_simulation('demo')
        self.assertEqual(s.list_jobs(), [])


def repr_path(p):
    return f'Path({str(p)!r})'


if __name__ == '__main__':
    unittest.main()

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import monitoring


class Monitoring(TestCase):
    def test_host_and_private_cgroups(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            proc = root / 'membership'
            group = root / 'system.slice' / 'docker-demo.scope'
            group.mkdir(parents=True)
            proc.write_text('0::/system.slice/docker-demo.scope\n')
            (root / 'memory.max').write_text('max')
            limits = {'cpu.max': '1600000 100000', 'memory.max': '68719476736',
                      'memory.current': '939974656', 'pids.max': '256', 'pids.current': '33'}
            for key, value in limits.items():
                (group / key).write_text(value + '\n')
            self.assertEqual(monitoring.cgroup_limits(root, proc), limits)
            proc.write_text('0::/\n')
            self.assertEqual(monitoring.cgroup_limits(root, proc), {'memory.max': 'max'})
            proc.write_text('0::/../\n')
            self.assertEqual(monitoring.cgroup_limits(root, proc), {})

    @patch.dict(os.environ, OLLAMA_BASE_URL='http://ollama:11434')
    @patch('monitoring.http.client.HTTPConnection')
    def test_loaded_models(self, client):
        response = client.return_value.getresponse.return_value
        response.status = 200
        response.read.return_value = json.dumps({'models': [
            dict(name='one', size_vram=200, details={'quantization_level':'Q4'}),
            dict(name='two', size_vram=0)]}).encode()
        result = monitoring.loaded_models()
        self.assertEqual(result['models'][0]['quantization'], 'Q4')
        self.assertEqual(result['total_vram_bytes'], 200)
        client.return_value.request.assert_called_once_with('GET','/api/ps',headers={'Accept':'application/json'})
        response.read.return_value = b'{"models":[{"name":"unknown"}]}'
        self.assertIsNone(monitoring.loaded_models()['total_vram_bytes'])
        response.read.return_value = b'{"models":[]}'
        self.assertEqual(monitoring.loaded_models()['count'], 0)
        response.status = 302
        self.assertFalse(monitoring.loaded_models()['available'])
        client.return_value.request.side_effect = TimeoutError()
        self.assertIsNone(monitoring.loaded_models()['models'])

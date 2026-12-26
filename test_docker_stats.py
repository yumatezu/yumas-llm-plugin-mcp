import json
from pathlib import Path
import tempfile
import io
import unittest
from unittest.mock import patch

import docker_stats as ds

CID = 'a' * 64
STATS = dict(cpu_stats=dict(cpu_usage=dict(total_usage=150), system_cpu_usage=300, online_cpus=4),
             precpu_stats=dict(cpu_usage=dict(total_usage=50), system_cpu_usage=100),
             memory_stats=dict(usage=120, limit=200, stats=dict(inactive_file=20)),
             networks=dict(eth0=dict(rx_bytes=10, tx_bytes=12), eth1=dict(rx_bytes=1, tx_bytes=2)),
             blkio_stats=dict(io_service_bytes_recursive=[dict(op='Read', value=23),
                                                          dict(op='Write', value=2)]),
             pids_stats=dict(current=5))


class DockerTests(unittest.TestCase):
    def test_metrics(self):
        self.assertEqual(ds.metrics(STATS), dict(cpu_percent=200, memory_bytes=100,
                         memory_limit_bytes=200, memory_percent=50, network_rx_bytes=11,
                         network_tx_bytes=14, block_read_bytes=23, block_write_bytes=2, pids=5))
        self.assertIsNone(ds.cpu_percent({}))
        self.assertEqual(ds.metrics(dict(memory_stats=dict(usage=50, stats=dict(
            total_inactive_file=12))))['memory_bytes'], 38)

    def test_paths_and_disappearing_container(self):
        def engine(path):
            if path == '/containers/json?all=0':
                return [dict(Id=cid, Names=['/app'], Image='img', Labels={'secret': 'private'},
                             Command='secret', State=state) for cid, state in
                        [(CID, 'running'), ('b'*64, 'running'), ('c'*64, 'exited'), ('../', 'running')]]
            if path == '/containers/' + CID + '/stats?stream=false':
                return STATS
            if path == '/containers/' + 'b'*64 + '/stats?stream=false':
                raise OSError()
            self.fail(path)
        with patch.object(ds, 'get', engine):
            rows = ds.snapshot()['containers']
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]['name'], 'app')
        self.assertIn('error', rows[1])
        self.assertNotIn('secret', json.dumps(rows))

    def test_socket_protocol(self):
        def response(body):
            return io.BytesIO(b'HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n' + json.dumps(body).encode())

        with tempfile.TemporaryDirectory() as tmp, patch.object(ds.socket, 'socket') as factory:
            cache = Path(tmp)/'cache'
            sock = factory.return_value
            sock.makefile.side_effect = [
                response([dict(Id=CID, State='running', Names=['/runner'])]), response(STATS)]
            ds.publish(cache)
            sock.connect.assert_called_with('/opt/docker-private/docker.sock')
            requests = [call.args[0].decode().splitlines()[0] for call in sock.sendall.call_args_list]
            self.assertEqual(requests, ['GET /containers/json?all=0 HTTP/1.1',
                                        'GET /containers/'+CID+'/stats?stream=false HTTP/1.1'])
            self.assertEqual(json.loads(cache.read_text())['containers'][0]['cpu_percent'], 200)

import os
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import uvicorn

from archive_queue import ArchiveQueue
from unraid.pull import Receiver

TOKEN = "b"*64


class TransferTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.source, self.state, self.dest = [root / d for d in ('source','state','dest')]
        for d in (self.source, self.state, self.dest):
            d.mkdir()
        self.file = self.source / 'test.bin'
        self.data = os.urandom(1024**2+15)
        self.file.write_bytes(self.data)
        self.queue = ArchiveQueue(self.source, self.state, TOKEN)
        sock = socket.socket()
        sock.bind(('127.0.0.1', 0))
        self.addCleanup(sock.close)
        server = uvicorn.Server(uvicorn.Config(self.queue, lifespan='off', log_level='error'))
        t = threading.Thread(target=server.run, kwargs={'sockets':[sock]}, daemon=True)
        t.start()
        self.addCleanup(t.join, 3)
        self.addCleanup(setattr, server, 'should_exit', True)
        for _ in range(200):
            if server.started:
                break
            time.sleep(.01)
        self.assertTrue(server.started)
        self.client = Receiver(self.dest, 'http://127.0.0.1:'+str(sock.getsockname()[1]), TOKEN, 2**30, 0)

    def test_restart_snapshot_and_receipt(self):
        entry = self.queue.enqueue(self.file.name)
        self.file.write_bytes(b'new')
        other = ArchiveQueue(self.source, self.state, TOKEN)
        self.client.poll()
        self.assertEqual(other.status(entry['id'])['state'], 'archived')
        self.assertEqual((self.dest / entry['id'] / self.file.name).read_bytes(), self.data)
        self.assertEqual(self.file.read_bytes(), b'new')
        self.assertFalse(list(self.queue.folder.glob('*.blob')))
        self.assertEqual(self.client.request('pending'), [])

    def test_lost_ack(self):
        item = self.queue.enqueue(self.file.name)
        real = self.client.request
        def drop(path, **kwargs):
            if path.endswith('/ack'):
                raise ConnectionError()
            return real(path, **kwargs)
        with patch.object(self.client, 'request', drop), self.assertRaises(ConnectionError):
            self.client.save(item)
        self.assertEqual(self.queue.status(item['id'])['state'], 'queued')
        self.client.save(item)
        self.assertEqual(len(list(self.dest.iterdir())), 1)
        self.assertEqual(self.queue.status(item['id'])['state'], 'archived')

    def test_corruption_and_conflict(self):
        item = self.queue.enqueue(self.file.name)
        blob = self.queue.folder / (item['id']+'.blob')
        blob.write_bytes(b'x'*len(self.data))
        with self.assertRaisesRegex(ValueError, 'Checksum'):
            self.client.save(item)
        folder = self.dest / item['id']
        folder.mkdir()
        existing = folder / self.file.name
        existing.write_bytes(b'keep')
        with self.assertRaises(ValueError):
            self.client.save(item)
        self.assertEqual(existing.read_bytes(), b'keep')
        self.assertEqual(self.queue.status(item['id'])['state'], 'queued')

    def test_scope_limits_and_paths(self):
        (self.source / 'link').symlink_to(self.file)
        for name in ('link','../test.bin','/etc/passwd'):
            with self.assertRaises((ValueError, OSError)):
                self.queue.enqueue(name)
        item = self.queue.enqueue(self.file.name)
        for name in ('../outside','/tmp/evil','..'):
            with self.assertRaises(ValueError):
                self.client.save(dict(item, filename=name))
        self.client.limit = 10
        with self.assertRaisesRegex(ValueError, 'quota'):
            self.client.save(item)
        with self.assertRaisesRegex(ValueError, '409'):
            self.client.request(item['id']+'/ack', ack='wrong')
        self.client.token = 'z'*64
        with self.assertRaisesRegex(ValueError, '401'):
            self.client.request('pending')

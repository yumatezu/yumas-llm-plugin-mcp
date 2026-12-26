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
        entry = self.queue.enqueue(self.file.name, 'Hermes Setup Title')
        self.file.write_bytes(b'new')
        other = ArchiveQueue(self.source, self.state, TOKEN)
        self.client.poll()
        self.assertEqual(other.status(entry['id'])['state'], 'archived')
        self.assertEqual((self.dest / 'Hermes-Setup-Title' / self.file.name).read_bytes(), self.data)
        self.assertEqual(self.file.read_bytes(), b'new')
        self.assertFalse(list(self.queue.folder.glob('*.blob')))
        self.assertEqual(self.client.request('pending'), [])

    def test_lost_ack(self):
        item = self.queue.enqueue(self.file.name, 'Hermes Setup Title')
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
        item = self.queue.enqueue(self.file.name, 'Hermes Setup Title')
        blob = self.queue.folder / (item['id']+'.blob')
        blob.write_bytes(b'x'*len(self.data))
        with self.assertRaisesRegex(ValueError, 'Checksum'):
            self.client.save(item)
        folder = self.dest / item['folder']
        folder.mkdir(exist_ok=True)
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
                self.queue.enqueue(name, 'Test')
        item = self.queue.enqueue(self.file.name, 'Hermes Setup Title')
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

    def test_group_and_version(self):
        a = self.queue.enqueue('test.bin', 'Hermes Setup Title')
        self.file.write_bytes(b'new')
        b = self.queue.enqueue('test.bin', 'Hermes Setup Title')
        (self.source / 'file.txt').write_text('hi')
        self.queue.enqueue('file.txt', 'Hermes-Setup-Title')
        self.queue.enqueue('file.txt', '会津大学 / 実験')
        self.client.poll()
        folder = self.dest / 'Hermes-Setup-Title'
        self.assertEqual((folder / 'test.bin').read_bytes(), self.data)
        self.assertEqual((folder / 'test-2.bin').read_bytes(), b'new')
        self.assertEqual((folder / 'file.txt').read_text(), 'hi')
        self.assertEqual((self.dest / '会津大学-実験' / 'file.txt').read_text(), 'hi')
        self.assertNotEqual(a['id'], b['id'])
        self.assertEqual(self.client.request('pending'), [])

    def test_untrusted_folder(self):
        item = self.queue.enqueue('test.bin', 'Example')
        for folder in ('..','/outside','../escape','a/b','a.b', '0'*32, '.mcp-incoming'):
            with self.assertRaises(ValueError):
                self.client.save(dict(item, folder=folder))
        (self.dest / 'Example').symlink_to(self.state)
        with self.assertRaises(ValueError):
            self.client.save(item)
        with self.assertRaises(ValueError):
            self.queue.enqueue('test.bin', '...')

    def test_legacy_database(self):
        import hashlib
        self.queue.query('DROP TABLE transfers')
        self.queue.query('CREATE TABLE transfers (id TEXT PRIMARY KEY, filename TEXT, size INTEGER, sha256 TEXT, state TEXT)')
        key = '1'*32
        (self.queue.folder / (key+'.blob')).write_bytes(self.data)
        self.queue.query('INSERT INTO transfers VALUES (?,?,?,?,?)',
                         (key, 'file.bin', len(self.data), hashlib.sha256(self.data).hexdigest(), 'queued'))
        ArchiveQueue(self.source, self.state, TOKEN)
        self.client.poll()
        self.assertEqual((self.dest / key / 'file.bin').read_bytes(), self.data)
        self.assertEqual(self.queue.status(key)['state'], 'archived')

    def test_publish_without_hard_links(self):
        from unraid.pull import publish
        target = self.dest / 'file.txt'
        pending = self.dest / 'tmp'
        pending.write_bytes(b'first')
        with patch('unraid.pull.os.link', side_effect=AssertionError):
            publish(pending, target)
            pending.write_bytes(b'next')
            with self.assertRaises(FileExistsError):
                publish(pending, target)
        self.assertEqual(target.read_bytes(), b'first')

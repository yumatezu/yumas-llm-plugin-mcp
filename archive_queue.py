"""Workspace snapshots and a separate, narrowly scoped pull API."""
import hashlib
import hmac
import os
import re
import sqlite3
import unicodedata
import stat
import threading
import uuid
from contextlib import closing, contextmanager
from pathlib import Path

from starlette.applications import Starlette
from starlette.responses import JSONResponse, StreamingResponse, Response
from starlette.routing import Route

GIB = 1024**3
CHUNK = 1024**2


def chat_folder(title):
    # Preserve case and Unicode letters, including Japanese chat titles.
    title = unicodedata.normalize('NFKC', title)
    folder = re.sub(r'[\W_]+', '-', title).strip('-')
    folder = folder.encode()[:160].decode('utf-8', 'ignore').rstrip('-')
    if not folder:
        raise ValueError("Supply a chat title containing letters or numbers")
    if re.fullmatch(r'(?i:con|prn|aux|nul|com[0-9]|lpt[0-9]|[a-f0-9]{32})', folder):
        folder = 'Chat-' + folder
    return folder


@contextmanager
def source_file(root, name):
    parts = Path(name).parts
    if not parts or Path(name).is_absolute() or '..' in parts:
        raise ValueError("Use a workspace-relative file path")
    flags = os.O_RDONLY | os.O_NOFOLLOW
    parent = os.open(root, flags | os.O_DIRECTORY)
    try:
        for part in parts[:-1]:
            child = os.open(part, flags | os.O_DIRECTORY, dir_fd=parent)
            os.close(parent)
            parent = child
        fd = os.open(parts[-1], flags | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, 'rb') as stream:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ValueError("Expected a regular file")
            yield stream
    finally:
        os.close(parent)


class ArchiveQueue:
    def __init__(self, root, state, token):
        self.root = root
        self.folder = state / 'outbox'
        self.token = token.encode()
        self.lock = threading.Lock()
        self.app = Starlette(routes=[
            Route('/archive/pending', self.pending),
            Route('/archive/{key}/data', self.download),
            Route('/archive/{key}/ack', self.ack, methods=['POST']),
        ])
        if not token:
            return
        if len(token) < 32:
            raise ValueError("Archive token too short")
        self.folder.mkdir(mode=0o700, exist_ok=True)
        self.query("""CREATE TABLE IF NOT EXISTS transfers (
            id TEXT PRIMARY KEY, filename TEXT, size INTEGER, sha256 TEXT, state TEXT)""")
        if 'folder' not in {row['name'] for row in self.query('PRAGMA table_info(transfers)')}:
            self.query("ALTER TABLE transfers ADD COLUMN folder TEXT")
        self.query("CREATE UNIQUE INDEX IF NOT EXISTS destinations ON transfers(folder, filename)")
        # One MCP process owns this directory. Recover interrupted staging/cleanup.
        for p in self.folder.glob('*.blob'):
            if not self.query("SELECT 1 FROM transfers WHERE id=? AND state='queued'", (p.stem,)):
                p.unlink()

    def query(self, sql, args=()):
        if not self.token:
            raise ValueError("Set UNRAID_PULL_TOKEN to enable archiving")
        with closing(sqlite3.connect(self.folder / 'queue.db')) as db, db:
            db.row_factory = sqlite3.Row
            return [dict(r) for r in db.execute(sql, args)]

    def status(self, key):
        rows = self.query("SELECT * FROM transfers WHERE id=?", (key,))
        if not rows:
            raise ValueError("Unknown archive ID")
        return rows[0]

    def destination_name(self, folder, name):
        # Reserve filenames across pending and completed copies, including retries.
        taken = {row['filename'].casefold() for row in self.query(
            "SELECT filename FROM transfers WHERE folder=?", (folder,))}
        suffix = Path(name).suffix
        stem = name.removesuffix(suffix)
        candidate = name
        number = 1
        while candidate.casefold() in taken:
            number += 1
            tail = f'-{number}{suffix}'
            if len(tail.encode()) >= 255:
                raise ValueError("Rename the file with a shorter extension")
            candidate = stem.encode()[:255-len(tail.encode())].decode('utf-8', 'ignore') + tail
        return candidate

    def enqueue(self, filename, chat_title):
        if not self.token:
            raise ValueError("Set UNRAID_PULL_TOKEN to enable archiving")
        folder = chat_folder(chat_title)
        with self.lock, source_file(self.root, filename) as src:
            before = os.fstat(src.fileno())
            used = self.query("SELECT COALESCE(SUM(size),0) AS n FROM transfers WHERE state='queued'")[0]['n']
            if not Path(filename).name.isprintable() or chr(92) in Path(filename).name:
                raise ValueError("Unsupported filename")
            if before.st_size > 10*GIB or used + before.st_size > 20*GIB:
                raise ValueError("Archive limit exceeded (10 GiB/file, 20 GiB queued)")
            name = self.destination_name(folder, Path(filename).name)
            key = uuid.uuid4().hex
            blob = self.folder / (key + '.blob')
            digest = hashlib.sha256()
            with blob.open('xb') as out:
                try:
                    remaining = before.st_size
                    while remaining:
                        block = src.read(min(remaining, CHUNK))
                        if not block:
                            raise ValueError("File truncated during copy")
                        remaining -= len(block)
                        digest.update(block)
                        out.write(block)
                    if os.fstat(src.fileno()).st_ctime_ns != before.st_ctime_ns:
                        raise ValueError("File changed during copy")
                    out.flush()
                    os.fsync(out.fileno())
                    self.query("INSERT INTO transfers (id, filename, size, sha256, state, folder) VALUES (?,?,?,?,'queued',?)",
                               (key, name, before.st_size, digest.hexdigest(), folder))
                except BaseException:
                    blob.unlink(missing_ok=True)
                    raise
            return self.status(key)

    async def __call__(self, scope, receive, send):
        values = [v for k,v in scope['headers'] if k.lower() == b'authorization']
        if not self.token or len(values) != 1 or not hmac.compare_digest(values[0], b'Bearer '+self.token):
            return await Response(status_code=401)(scope, receive, send)
        await self.app(scope, receive, send)

    def pending(self, request):
        # Legacy receivers would silently publish new transfers under UUIDs.
        legacy = "" if request.headers.get("x-archive-layout") == "chat-v1" else " AND folder IS NULL"
        return JSONResponse(self.query("SELECT * FROM transfers WHERE state='queued'" +
                                       legacy + " ORDER BY rowid LIMIT 16"))

    def download(self, request):
        key = request.path_params['key']
        rows = self.query("SELECT size FROM transfers WHERE id=? AND state='queued'", (key,))
        if not rows:
            return Response(status_code=404)

        def blocks():
            with (self.folder / (key+'.blob')).open('rb') as src:
                yield from iter(lambda: src.read(CHUNK), b'')
        return StreamingResponse(blocks(), media_type='application/octet-stream',
                                 headers={'Content-Length': str(rows[0]['size'])})

    def ack(self, request):
        key = request.path_params['key']
        digest = request.headers.get('x-archive-sha256', '')
        if not self.query('SELECT 1 FROM transfers WHERE id=? AND sha256=?', (key, digest)):
            return Response(status_code=409)
        self.query("UPDATE transfers SET state='archived' WHERE id=?", (key,))
        (self.folder / (key+'.blob')).unlink(missing_ok=True)
        return Response(status_code=204)

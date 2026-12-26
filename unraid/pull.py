"""Single Unraid consumer. Never follow URLs or use directory names from the producer."""
import hashlib
import http.client
import json
import os
import re
import shutil
import time
from pathlib import Path
from urllib.parse import urlsplit

GIB = 1024**3
BLOCK = 1024**2


def sync_dir(folder):
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class Receiver:
    def __init__(self, root, origin, token, limit, reserve):
        self.root = root
        self.limit, self.reserve = limit, reserve
        url = urlsplit(origin)
        if (url.scheme not in ('http', 'https') or not url.hostname or url.username is not None
                or url.path not in ('', '/') or url.query or url.fragment or len(token) < 32):
            raise ValueError("Check RESEARCH_URL and UNRAID_PULL_TOKEN")
        self.url, self.token = url, token

    def request(self, path, output=None, ack=None):
        cls = http.client.HTTPSConnection if self.url.scheme == 'https' else http.client.HTTPConnection
        conn = cls(self.url.hostname, self.url.port, timeout=60)
        headers = {'Authorization': 'Bearer ' + self.token}
        if ack:
            headers['X-Archive-SHA256'] = ack
        try:
            conn.request('POST' if ack else 'GET', '/archive/'+path, headers=headers)
            with conn.getresponse() as response:
                if response.status != (204 if ack else 200):
                    raise ValueError(f"Unexpected HTTP status {response.status}")
                if output:
                    return output(response)
                if not ack:
                    return json.loads(response.read(65536))
        finally:
            conn.close()

    def save(self, item):
        key, name, size, digest = (item[k] for k in ('id','filename','size','sha256'))
        if (not re.fullmatch('[0-9a-f]{32}', key) or not re.fullmatch('[0-9a-f]{64}', digest)
                or type(size) is not int or not 0 <= size <= 10*GIB or not name
                or len(name.encode()) > 255 or name in ('.','..') or '/' in name or chr(92) in name
                or not name.isprintable()):
            raise ValueError("Invalid archive entry")
        final = self.root / key
        target = final / name
        staging = self.root / '.mcp-incoming'
        if final.is_symlink() or target.is_symlink():
            raise ValueError("Unsafe archive target")
        if not final.exists():
            if sum(1 for _ in self.root.iterdir()) >= 10000:
                raise ValueError("Archive file count limit reached")
            used = sum(p.stat().st_size for p in self.root.glob('*/*') if p.is_file())
            if used + size > self.limit or shutil.disk_usage(self.root).free < self.reserve + size:
                raise ValueError("Archive quota or free space reserve reached")
            staging.mkdir(mode=0o700)
            pending = staging / name
            try:
                with pending.open('xb') as out:
                    def copy(response):
                        if response.length != size:
                            raise ValueError("Unexpected content length")
                        while block := response.read(BLOCK):
                            out.write(block)
                    self.request(key+'/data', output=copy)
                    out.flush()
                    os.fsync(out.fileno())
                self.verify(staging / name, size, digest)
                sync_dir(staging)
                staging.rename(final)
            finally:
                if staging.exists():
                    pending.unlink(missing_ok=True)
                    staging.rmdir()
        else:
            # The last acknowledgement may have been lost.
            self.verify(target, size, digest)
        sync_dir(self.root)
        self.request(key+'/ack', ack=digest)
        print(f"Archived {key} ({size} bytes)", flush=True)

    @staticmethod
    def verify(path, size, digest):
        if not path.is_file() or path.stat().st_size != size:
            raise ValueError("Missing or incomplete file")
        with path.open('rb') as f:
            if hashlib.file_digest(f, 'sha256').hexdigest() != digest:
                raise ValueError("Checksum mismatch")

    def poll(self):
        entries = self.request('pending')
        if not isinstance(entries, list) or len(entries) > 16:
            raise ValueError("Invalid queue")
        for item in entries:
            try:
                self.save(item)
            except Exception as exc:
                print("Transfer deferred:", type(exc).__name__, str(exc)[:160], flush=True)


if __name__ == '__main__':
    os.umask(0o077)
    root = Path('/archive')
    receiver = Receiver(root, os.environ['RESEARCH_URL'], os.environ['UNRAID_PULL_TOKEN'],
                        int(os.getenv('MAX_TOTAL_GIB', '100'))*GIB,
                        int(os.getenv('MIN_FREE_GIB', '10'))*GIB)
    # Reserved for this worker only. Keep interrupted downloads out of final folders.
    partial = root / '.mcp-incoming'
    if partial.exists():
        # Preserve any incomplete file from a killed process for inspection.
        partial.rename(root / ('.interrupted-' + str(time.time_ns())))
    while True:
        try:
            receiver.poll()
        except Exception as exc:
            print("Poll failed:", type(exc).__name__, str(exc)[:160], flush=True)
        time.sleep(30)

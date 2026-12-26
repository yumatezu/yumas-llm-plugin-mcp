"""A single request slot shared by the container and the Linux host."""
from contextlib import contextmanager
import fcntl
import json
import os
import re
import stat
import tempfile
import time
import uuid

REQUEST = 'update-request.json'
STATUS = 'update-result.json'
HEARTBEAT = 'updater-heartbeat.json'


def valid_sha(value):
    return isinstance(value, str) and bool(re.fullmatch('[0-9a-f]{40}', value))


@contextmanager
def lease(directory, exclusive=False):
    # Both ends open the same bind-mounted directory. Jobs retain a duplicate
    # of the shared descriptor until completion (closing, not LOCK_UN, releases it).
    fd = os.open(directory, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_NB | (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH))
        yield fd
    finally:
        os.close(fd)


def read(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return {}
    with os.fdopen(fd, 'rb') as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError('Invalid update record')
        raw = stream.read(4097)
        if len(raw) > 4096:
            raise ValueError('Oversized update record')
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError('Invalid update record')
        return data


def write(path, data):
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.update-')
    try:
        with os.fdopen(fd, 'w') as stream:
            json.dump(data, stream)
            os.fchmod(stream.fileno(), 0o644)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def status(directory, active):
    request = read(directory / REQUEST)
    result = read(directory / STATUS)
    stamp = read(directory / HEARTBEAT).get('time')
    online = type(stamp) in (int, float) and 0 <= time.time() - stamp < 120
    info = dict(updater_recent=online, managed_jobs=active)
    if not request:
        return dict(info, state='no_pending_request', last_update=result or None)
    if request.get('id') and request['id'] == result.get('id'):
        return dict(info, **result)
    state = 'waiting_for_jobs' if active else 'queued'
    if not online or request.get('version') != 1:
        state = 'awaiting_host_updater'
    return dict(info, state=state, request=request)


def enqueue(directory, sha, active):
    if not valid_sha(sha):
        raise ValueError('Use a full lowercase commit SHA')
    with lease(directory):
        target = directory / REQUEST
        if target.exists():
            if read(target).get('commit') != sha:
                raise ValueError('Another update is pending')
        else:
            write(target, dict(version=1, id=uuid.uuid4().hex, commit=sha, queued=time.time()))
        return status(directory, active)


def cancel(directory, active):
    with lease(directory):
        (directory / REQUEST).unlink(missing_ok=True)
        return status(directory, active)

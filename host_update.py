"""One host-only deployment tick. Run via systemd as the repository owner."""
import argparse
import os
from pathlib import Path
import re
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import update_queue as queue

STATE = ROOT / 'state'
IMAGE = 'yumas-llm-plugin-mcp:latest'
COMPOSE = ('docker', 'compose')
SERVICES = {'research', 'chatgpt', 'hermes', 'claude'}
HEALTH = """
import http.client, json, time, pathlib
conn = http.client.HTTPConnection('127.0.0.1', 18765, timeout=3)
conn.request('GET','/mcp')
if conn.getresponse().status != 401: raise SystemExit(1)
for name, limit in [('/gpu-labels/names.json',8),('/docker-stats/snapshot.json',30)]:
    data = json.loads(pathlib.Path(name).read_text())
    stamp = data[0] if isinstance(data,list) else data['sampled_at']
    if not 0 <= time.time()-stamp < limit: raise SystemExit(1)
"""
# Research itself answers this path, so 401 proves the gateway can reach it.
GATEWAY_HEALTH = """
import http.client
conn = http.client.HTTPConnection('127.0.0.1', 18765, timeout=5)
conn.request('GET','/archive/pending')
if conn.getresponse().status != 401: raise SystemExit(1)
"""


def run(*args, timeout=120, capture=True):
    p = subprocess.run(args, cwd=ROOT, text=True, check=True, timeout=timeout,
                       stdin=subprocess.DEVNULL, stdout=subprocess.PIPE if capture else None,
                       env={**os.environ, 'GIT_TERMINAL_PROMPT': '0'})
    return p.stdout.strip() if capture else ''


def services(*args):
    return set(run(*COMPOSE, *args).split())


def ready():
    for attempt in range(20):
        try:
            run(*COMPOSE, 'exec', '-T', 'research', 'python', '-I', '-c', HEALTH, timeout=10)
            run(*COMPOSE, 'exec', '-T', 'hermes', 'python', '-I', '-c', GATEWAY_HEALTH, timeout=10)
            if services('ps', '--status', 'running', '--services') == SERVICES:
                return True
        except (subprocess.SubprocessError, OSError):
            pass
        time.sleep(3)
    return False


def deploy(sha, report):
    if not queue.valid_sha(sha):
        raise ValueError('Invalid SHA')
    report('checking')
    if run('git', 'branch', '--show-current') != 'main':
        raise RuntimeError('Switch to main')
    if run('git', 'status', '--porcelain', '--untracked-files=no'):
        raise RuntimeError('Tracked files have local changes')
    run('git', 'fetch', '--no-tags', 'origin', 'refs/heads/main:refs/remotes/origin/main')
    if run('git', 'rev-parse', 'refs/remotes/origin/main') != sha:
        raise RuntimeError('Request differs from origin/main')
    run('git', 'merge-base', '--is-ancestor', 'HEAD', sha)
    old = run('docker', 'inspect', '--format', '{{.Image}}', 'yumas-llm-plugin-mcp')
    if not re.fullmatch(r'sha256:[0-9a-f]{64}', old):
        raise RuntimeError('Cannot identify the running image')
    run('docker', 'image', 'tag', old, 'yumas-llm-plugin-mcp:previous')
    run('git', 'merge', '--ff-only', sha)
    if run('git', 'rev-parse', 'HEAD') != sha:
        raise RuntimeError('Checkout changed')
    if services('--profile', '*', 'config', '--services') != SERVICES:
        raise RuntimeError('Unexpected Compose services')
    report('building')
    replaced = False
    try:
        run(*COMPOSE, 'build', 'research', capture=False, timeout=7200)
        if run('git', 'rev-parse', 'HEAD') != sha or run('git', 'status', '--porcelain', '--untracked-files=no'):
            raise RuntimeError('Checkout changed while building')
        report('restarting')
        replaced = True
        run(*COMPOSE, 'up', '-d', '--no-build', '--pull', 'never', '--force-recreate')
        report('verifying')
        if not ready():
            raise RuntimeError('Readiness check failed')
    except Exception:
        run('docker', 'image', 'tag', old, IMAGE)
        if replaced:
            report('restoring_image')
            run(*COMPOSE, 'up', '-d', '--no-build', '--pull', 'never', '--force-recreate')
            if not ready():
                raise RuntimeError('Previous image failed readiness check')
            return 'rolled_back'
        raise
    return 'deployed'


def process(directory, manual=None):
    target = directory / queue.REQUEST
    request = queue.read(target)
    if not manual and not request:
        return
    if manual and request and request.get('commit') != manual:
        raise RuntimeError('Pending request differs from manual SHA')
    if not manual and request.get('version') != 1:
        raise RuntimeError('Legacy request needs manual approval or cancellation')
    sha = manual or request.get('commit')
    if not queue.valid_sha(sha):
        raise ValueError('Invalid SHA')
    ident = request.get('id') or 'manual'
    if ident != 'manual' and not re.fullmatch('[a-f0-9]{32}', ident):
        raise ValueError('Invalid request ID')
    if not manual:
        last = queue.read(directory / queue.STATUS)
        if last.get('id') == ident:
            # Do not replay a deployment interrupted by a host restart.
            if last.get('state') not in ('deployed', 'rolled_back', 'failed'):
                queue.write(directory / queue.STATUS, dict(last, state='interrupted',
                                                          phase=last.get('state')))
            target.unlink(missing_ok=True)
            return
    phase = 'checking'

    def report(state, **extra):
        nonlocal phase
        phase = state
        queue.write(directory / queue.STATUS, dict(id=ident, commit=sha, time=time.time(),
                                                    state=state, **extra))

    try:
        result = deploy(sha, report)
    except Exception as error:
        # Fixed messages only. Never return command output or environment values.
        if isinstance(error, RuntimeError):
            reason = str(error)
        elif isinstance(error, subprocess.SubprocessError):
            reason = 'Host command failed. Check journalctl -u yumas-mcp-update.service'
        else:
            reason = type(error).__name__
        report('failed', phase=phase, error=reason)
        raise
    else:
        report(result)
        if result != 'deployed':
            raise RuntimeError('Restored previous image. Check the service journal.')
    finally:
        target.unlink(missing_ok=True)


def tick(directory, manual=None):
    if directory.is_symlink():
        raise RuntimeError('Invalid state directory')
    if not manual:
        queue.write(directory / queue.HEARTBEAT, {'time': time.time()})
        if not (directory / queue.REQUEST).exists():
            return
    from contextlib import ExitStack
    with ExitStack() as stack:
        try:
            stack.enter_context(queue.lease(directory, exclusive=True))
        except BlockingIOError:
            if manual:
                raise RuntimeError('Jobs or updater active. Retry when idle.')
            return
        process(directory, manual)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--manual')
    args = parser.parse_args()
    if os.geteuid() == 0 or Path('/.dockerenv').exists():
        raise SystemExit('Run as the non-root repository owner on the Ubuntu host')
    tick(STATE, args.manual)

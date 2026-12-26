"""Publish GPU task names without exposing host /proc to MCP jobs."""
import csv
import io
import json
import os
from pathlib import Path
import re
import subprocess
import time

CACHE = Path('/gpu-labels/names.json')
INVALID = re.compile(r'[^A-Za-z0-9_.+ :()-]')


EMBEDDED = os.getenv('EMBED_COLLECTORS') == '1'
PASSWD = Path('/opt/gpu-private/passwd' if EMBEDDED else '/host-passwd')
PROC = Path('/opt/gpu-private/proc' if EMBEDDED else '/proc')
USER = re.compile(r'[A-Za-z_][A-Za-z0-9_.-]{0,63}\$?')
MODULE = re.compile(r'[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*', re.ASCII)
SCRIPT = re.compile(r'[\w./][\w./ +()-]*\.(?:py|pyw|pyz|sh|js|mjs|R|jl)')
APP = re.compile(r'[A-Za-z_][\w.]*:[A-Za-z_][\w.]*', re.ASCII)


def accounts(path):
    users = {}
    try:
        with path.open(errors='replace') as source:
            for line in source:
                fields = line.split(':', 3)
                if len(fields) == 4 and USER.fullmatch(fields[0]):
                    users.setdefault(fields[2], fields[0])
    except OSError:
        pass
    return users


def entrypoint(argv):
    """Recognize launch syntax only. Never search arbitrary application options."""
    if not argv:
        return ''
    program = os.path.basename(argv[0])
    args = iter(argv[1:])
    if re.fullmatch(r'(?:python|pypy)(?:\d+(?:\.\d+)?)?t?', program):
        for arg in args:
            if arg == '--':
                arg = next(args, '')
                break
            if arg in ('-W', '-X', '--check-hash-based-pycs'):
                next(args, None)
                continue
            if re.fullmatch(r'-[bBdEiIOPqRsSuvVx]+|-[WX].+', arg):
                continue
            if arg.startswith('-c'):
                return 'python -c'
            if arg.startswith('-m'):
                module = arg[2:] or next(args, '')
                if len(module) > 200 or not MODULE.fullmatch(module):
                    return ''
                if module == 'uvicorn':
                    return uvicorn_target(args)
                return 'python -m ' + module
            break
        else:
            return ''
        if os.path.basename(arg) == 'uvicorn':
            return uvicorn_target(args)
        extensions = ('.py', '.pyw', '.pyz')
    elif program == 'uvicorn':
        return uvicorn_target(args)
    elif program in ('bash', 'sh', 'node', 'Rscript', 'julia'):
        arg = next(args, '')
        extensions = {'node': ('.js', '.mjs'), 'Rscript': ('.R',),
                      'julia': ('.jl',)}.get(program, ('.sh',))
    else:
        return ''
    if len(arg) <= 512 and arg.endswith(extensions) and SCRIPT.fullmatch(arg):
        return arg
    return ''


def uvicorn_target(args):
    for arg in args:
        if arg in ('--host', '--port', '--workers', '--app-dir', '--log-level',
                   '--env-file', '--uds', '--fd', '--loop', '--http'):
            next(args, None)
        elif arg not in ('--factory', '--reload', '--no-access-log'):
            if len(arg) <= 200 and APP.fullmatch(arg):
                return 'uvicorn ' + arg
            break
    return 'uvicorn'


def read_task(directory, users):
    # Pin the proc directory so a recycled PID cannot mix two tasks' fields.
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        def opener(path, flags):
            return os.open(path, flags, dir_fd=fd)

        with open('comm', opener=opener, errors='replace') as source:
            name = INVALID.sub('_', source.read().rstrip('\n'))[:32]
        uid = target = ''
        try:
            with open('status', opener=opener, errors='replace') as source:
                for line in source:
                    if line.startswith('Uid:'):
                        fields = line.split()
                        if len(fields) >= 3 and fields[2].isdigit():
                            uid = fields[2]
                        break
        except OSError:
            pass
        try:
            with open('cmdline', 'rb', opener=opener) as source:
                # Discard any partial final argument. Never log or cache argv.
                argv = source.read(16384).decode(errors='replace').split('\0')[:-1]
            target = entrypoint(argv)
        except OSError:
            pass
        task = dict(name=name, uid=uid, user=users.get(uid, ''), target=target)
        try:
            with open('cgroup', opener=opener, errors='replace') as source:
                match = re.search(r'/(?:docker/|docker-)([a-f0-9]{64})(?:[.]scope)?(?:/|$)',
                                  source.read(16384), re.MULTILINE)
                if match:
                    task['container_id'] = match[1]
        except OSError:
            pass
        return task
    finally:
        os.close(fd)


def collect(rows, proc=PROC, passwd=PASSWD):
    users = accounts(passwd)
    names = {}
    for row in csv.reader(rows.splitlines(), skipinitialspace=True):
        if len(row) not in (2, 3) or not row[1].isascii() or not row[1].isdigit():
            continue
        gpu, pid = row[:2]
        try:
            task = read_task(proc / pid, users)
        except OSError:
            continue
        if len(row) == 3 and re.fullmatch(r'[0-9]{1,10}', row[2]):
            task['vram_mib'] = int(row[2])
        names[gpu + '/' + pid] = task
    return names


def publish(rows, cache=CACHE):
    names = collect(rows)
    tmp = cache.with_suffix('.tmp')
    tmp.write_text(json.dumps([time.time(), names]))
    tmp.replace(cache)


def format_processes(rows, cache=CACHE):
    names = {}
    try:
        stamp, data = json.loads(cache.read_text())
        if isinstance(data, dict) and 0 <= time.time() - stamp < 8:
            names = data
    except (OSError, ValueError, TypeError, OverflowError):
        pass
    result = io.StringIO()
    result.write('gpu_uuid, pid, process_name, used_gpu_memory [MiB], effective_user, effective_uid, entrypoint\n')
    writer = csv.writer(result, lineterminator='\n')
    for row in csv.reader(rows.splitlines(), skipinitialspace=True):
        if not row:
            continue
        if len(row) != 3 or not row[1].isdigit():
            raise ValueError('Unexpected GPU compute query output')
        gpu, pid, mem = row
        task = names.get(gpu + '/' + pid)
        if not isinstance(task, dict):
            task = {}
        name = task.get('name')
        if not isinstance(name, str) or not 0 < len(name) <= 32 or INVALID.search(name):
            name = '[Not Found]'
        uid, user, target = (task.get(k) for k in ('uid', 'user', 'target'))
        if not isinstance(uid, str) or not re.fullmatch(r'[0-9]{1,10}', uid):
            uid = user = ''
        if not isinstance(user, str) or not USER.fullmatch(user):
            user = ''
        if not isinstance(target, str) or len(target) > 512 or not re.fullmatch(
                r'[\w./][\w./ +():-]*', target):
            target = ''
        writer.writerow([gpu, pid, name, mem, user, uid, target])
    return result.getvalue()


if __name__ == '__main__':
    os.umask(0o022)
    while True:
        try:
            publish(subprocess.check_output(
                ['nvidia-smi', '--query-compute-apps=gpu_uuid,pid,used_gpu_memory', '--format=csv,noheader,nounits'],
                timeout=10, text=True))
        except (OSError, subprocess.SubprocessError):
            if not EMBEDDED:
                raise
            print('GPU snapshot unavailable. Retrying.', flush=True)
        time.sleep(2)

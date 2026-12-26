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


def collect(rows, proc=Path('/proc')):
    names = {}
    for row in csv.reader(rows.splitlines(), skipinitialspace=True):
        if len(row) != 2 or not row[1].isascii() or not row[1].isdigit():
            continue
        gpu, pid = row
        try:
            name = (proc / pid / 'comm').read_text(errors='replace').rstrip('\n')
        except OSError:
            continue  # Process exited or host policy denies visibility.
        if name:
            names[gpu + '/' + pid] = INVALID.sub('_', name)[:32]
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
    result.write('gpu_uuid, pid, process_name, used_gpu_memory [MiB]\n')
    writer = csv.writer(result, lineterminator='\n')
    for row in csv.reader(rows.splitlines(), skipinitialspace=True):
        if not row:
            continue
        if len(row) != 3 or not row[1].isdigit():
            raise ValueError('Unexpected GPU compute query output')
        gpu, pid, mem = row
        name = names.get(gpu + '/' + pid)
        if not isinstance(name, str) or not 0 < len(name) <= 32 or INVALID.search(name):
            name = '[Not Found]'
        writer.writerow([gpu, pid, name, mem])
    return result.getvalue()


if __name__ == '__main__':
    os.umask(0o022)
    while True:
        publish(subprocess.check_output(
            ['nvidia-smi', '--query-compute-apps=gpu_uuid,pid', '--format=csv,noheader'],
            timeout=10, text=True))
        time.sleep(2)

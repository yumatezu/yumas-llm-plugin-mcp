"""One-way Docker metrics publisher. No listener, user input or arbitrary API paths."""
from concurrent.futures import ThreadPoolExecutor
import http.client
import json
from pathlib import Path
import re
import socket
import os
import time

SOCKET = ('/opt/docker-private/docker.sock' if os.getenv('EMBED_COLLECTORS') == '1'
          else '/var/run/docker.sock')
CACHE = Path('/docker-stats/snapshot.json')


class Engine(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(6)
        self.sock.connect(SOCKET)


def get(path):
    conn = Engine('localhost')
    try:
        conn.request('GET', path)
        response = conn.getresponse()
        if response.status != 200:
            raise OSError('Engine request failed')
        return json.loads(response.read(16 * 1024 * 1024 + 1))
    finally:
        conn.close()


def cpu_percent(stats):
    now = stats.get('cpu_stats') or {}
    prev = stats.get('precpu_stats') or {}
    usage = now.get('cpu_usage') or {}
    cores = now.get('online_cpus') or len(usage.get('percpu_usage') or [])
    try:
        delta = usage['total_usage'] - prev['cpu_usage']['total_usage']
        system = now['system_cpu_usage'] - prev['system_cpu_usage']
    except (KeyError, TypeError):
        return None
    if cores and delta >= 0 and system > 0:
        return round(100 * cores * delta / system, 2)


def metrics(stats):
    mem = stats.get('memory_stats') or {}
    counters = mem.get('stats') or {}
    inactive = counters.get('total_inactive_file', counters.get('inactive_file', 0))
    used = mem.get('usage')
    if used is not None and 0 <= inactive < used:
        used -= inactive
    limit = mem.get('limit')
    nets = stats.get('networks') or {}
    io = (stats.get('blkio_stats') or {}).get('io_service_bytes_recursive')

    def disk(op):
        if io is not None:
            return sum(x['value'] for x in io if x['op'].lower() == op)

    return dict(cpu_percent=cpu_percent(stats), memory_bytes=used, memory_limit_bytes=limit,
                memory_percent=round(100 * used / limit, 2) if limit and used is not None else None,
                network_rx_bytes=sum(n['rx_bytes'] for n in nets.values()) if nets else None,
                network_tx_bytes=sum(n['tx_bytes'] for n in nets.values()) if nets else None,
                block_read_bytes=disk('read'), block_write_bytes=disk('write'),
                pids=(stats.get('pids_stats') or {}).get('current'))


def sample(row):
    try:
        stats = get('/containers/' + row['id'] + '/stats?stream=false')
        if not stats.get('cpu_stats') and not stats.get('memory_stats'):
            raise ValueError('empty sample')
        row.update(metrics(stats))
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError, AttributeError):
        row['error'] = 'stats unavailable'
    return row


def snapshot():
    rows = []
    for item in get('/containers/json?all=0'):
        cid = item['Id']
        if item.get('State') != 'running' or not re.fullmatch('[a-f0-9]{64}', cid):
            continue
        name = (item.get('Names') or [cid[:12]])[0].lstrip('/')
        rows.append(dict(id=cid, name=name, image=item.get('Image')))
    with ThreadPoolExecutor(max_workers=12) as pool:
        samples = list(pool.map(sample, rows))
    return dict(sampled_at=time.time(), containers=samples)


def publish(cache=CACHE):
    data = snapshot()
    tmp = cache.with_suffix('.tmp')
    tmp.write_text(json.dumps(data))
    tmp.replace(cache)


if __name__ == '__main__':
    while True:
        try:
            publish()
        except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError, AttributeError):
            print('Docker snapshot unavailable. Check the socket and daemon.', flush=True)
        time.sleep(5)

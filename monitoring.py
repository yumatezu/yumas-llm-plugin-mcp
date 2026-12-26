"""Container resource metrics and a fixed, read-only Ollama request."""
import http.client
import json
import os
from pathlib import Path
from urllib.parse import urlsplit


def cgroup_limits(root=Path('/sys/fs/cgroup'), membership=Path('/proc/self/cgroup')):
    """Resolve the unified cgroup in either Docker namespace layout."""
    try:
        group = next(line[3:] for line in membership.read_text().splitlines()
                     if line.startswith('0::/'))
    except (OSError, StopIteration):
        group = '/'
    if '..' in Path(group).parts:
        return {}
    directory = root / group.lstrip('/')
    result = {}
    for name in ('cpu.max', 'memory.max', 'memory.current', 'pids.max', 'pids.current'):
        try:
            result[name] = (directory / name).read_text().strip()
        except OSError:
            continue
    return result


def loaded_models():
    # The operator sets the origin. No caller-controlled URLs, redirects or proxies.
    url = urlsplit(os.getenv('OLLAMA_BASE_URL', 'http://host.docker.internal:11434'))
    if (url.scheme not in ('http', 'https') or not url.hostname or url.username is not None
            or url.path not in ('', '/') or url.query or url.fragment):
        raise ValueError('Set OLLAMA_BASE_URL to an HTTP(S) origin without credentials')
    client = http.client.HTTPSConnection if url.scheme == 'https' else http.client.HTTPConnection
    conn = client(url.hostname, url.port, timeout=4)
    try:
        conn.request('GET', '/api/ps', headers={'Accept': 'application/json'})
        response = conn.getresponse()
        if response.status != 200:
            return {'available': False, 'error': f'Ollama HTTP {response.status}', 'models': None}
        data = json.loads(response.read(1048577))
        models = data['models']
        if not isinstance(models, list):
            raise ValueError
        rows = []
        for m in models:
            if not isinstance(m, dict) or not isinstance(m.get('name'), str):
                raise ValueError
            details = m.get('details') or {}
            size = m.get('size_vram')
            row = {key: m.get(key) for key in ('name', 'model', 'digest', 'size',
                                                'expires_at', 'context_length')}
            row.update(size_vram=size if type(size) is int and size >= 0 else None,
                       quantization=details.get('quantization_level'),
                       parameter_size=details.get('parameter_size'))
            rows.append(row)
        sizes = [row['size_vram'] for row in rows]
        return {'available': True, 'count': len(rows), 'models': rows,
                'total_vram_bytes': sum(sizes) if None not in sizes else None}
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError, AttributeError):
        return {'available': False, 'models': None,
                'error': 'Cannot read Ollama /api/ps. Check OLLAMA_BASE_URL and connectivity.'}
    finally:
        conn.close()

ARG TUNNEL_VERSION=latest
FROM ghcr.io/openai/tunnel-client:${TUNNEL_VERSION} AS tunnel
FROM python:3.10-slim
RUN apt-get update && apt-get install -y --no-install-recommends git procps libgl1 libglib2.0-0 zlib1g && rm -rf /var/lib/apt/lists/*
COPY requirements.txt /tmp/requirements.txt
# CUDA 12.4 wheels compatible with the verified host driver 550.127.05.
RUN python -m pip install --no-cache-dir --upgrade pip setuptools wheel
RUN python -m pip install --no-cache-dir --prefer-binary \
    'torch==2.6.0+cu124' 'torchvision==0.21.0+cu124' \
    --index-url https://pypi.org/simple \
    --extra-index-url https://download.pytorch.org/whl/cu124
RUN pip install --no-cache-dir -r /tmp/requirements.txt && pip check
COPY --from=tunnel /usr/bin/tunnel-client /usr/local/bin/tunnel-client
COPY server.py supervisor.py /opt/research/
# The supervisor drops privileges before starting MCP. A restrictive checkout
# umask must not leave root-owned application code unreadable by that UID.
RUN chmod 0755 /opt/research && chmod 0644 /opt/research/server.py /opt/research/supervisor.py
USER 65534:65534
RUN cd /opt/research && python -I -c 'from pathlib import Path; [compile(p.read_bytes(), str(p), "exec") for p in map(Path, "server.py supervisor.py".split())]'
USER 0:0
ENV HOME=/tmp PYTHONUNBUFFERED=1
WORKDIR /opt/research
CMD ["python", "/opt/research/supervisor.py"]

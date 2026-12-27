ARG TUNNEL_VERSION=latest
ARG CLOUDFLARED_VERSION=2026.10.2
FROM ghcr.io/openai/tunnel-client:${TUNNEL_VERSION} AS tunnel
FROM cloudflare/cloudflared:${CLOUDFLARED_VERSION} AS cloudflared
# Engineering uses an independent conda environment so CAD/native libraries
# cannot change the main MCP/CUDA Python packages.
FROM mambaorg/micromamba:git-79bf814-ubuntu24.04 AS engineering-base
USER root

# OpenVSP and CadQuery require incompatible VTK versions. Keep them in
# separate prefixes and select the appropriate interpreter for each job.
FROM engineering-base AS engineering
RUN micromamba create --yes --prefix /opt/engineering --override-channels \
    -c conda-forge -c timryanb/label/no_graphics \
    'python=3.10' 'numpy=1.26.4' 'scipy=1.11.4' 'pandas=2.2.3' \
    'matplotlib-base=3.8' pip setuptools wheel \
    'timryanb/label/no_graphics::openvsp=3.41.0=py310_no_graphics_hdfb0524_100' \
    && micromamba clean --all --yes
RUN /opt/engineering/bin/python -m pip install --no-cache-dir --no-deps --no-build-isolation \
    'https://github.com/kegiljarhus/pyBEMT/archive/c5c7b6bb990f26e7fddafb8dca1199f1b5649bde.tar.gz'

FROM engineering-base AS cadquery
RUN micromamba create --yes --prefix /opt/cadquery --override-channels \
    -c conda-forge 'python=3.10' 'numpy=1.26.4' 'cadquery=2.5.2' \
    && micromamba clean --all --yes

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
COPY --from=cloudflared /usr/local/bin/cloudflared /usr/local/bin/cloudflared
RUN install -d -m 0755 /var/log/research
COPY --from=engineering /opt/engineering /opt/engineering
COPY --from=cadquery /opt/cadquery /opt/cadquery
COPY engineering_smoke.py /opt/research/engineering_smoke.py
# Fail the build before replacing the live service if any dependency or
# representative operation is broken in the final runtime image.
RUN /opt/engineering/bin/python /opt/research/engineering_smoke.py --component openvsp --manifest /opt/research/engineering-manifest.json \
    && /opt/cadquery/bin/python /opt/research/engineering_smoke.py --component cadquery --manifest /opt/research/cadquery-manifest.json
# These private parent directories gate the host monitoring mounts.
RUN install -d -m 0700 /opt/docker-private && install -d -m 0710 -g 65532 /opt/gpu-private
COPY --chmod=0444 gpu_labels.py docker_stats.py monitoring.py update_queue.py /opt/research/
COPY server.py supervisor.py service_logs.py archive_queue.py claude_access.py gateway.py /opt/research/
# The supervisor drops privileges before starting MCP. A restrictive checkout
# umask must not leave root-owned application code unreadable by that UID.
RUN chmod 0755 /opt/research && chmod 0644 /opt/research/server.py /opt/research/supervisor.py /opt/research/service_logs.py /opt/research/archive_queue.py /opt/research/claude_access.py /opt/research/gateway.py
USER 65534:65534
RUN cd /opt/research && python -I -c 'from pathlib import Path; [compile(p.read_bytes(), str(p), "exec") for p in map(Path, "server.py supervisor.py service_logs.py archive_queue.py claude_access.py gateway.py docker_stats.py gpu_labels.py monitoring.py update_queue.py".split())]'
USER 0:0
ENV HOME=/tmp PYTHONUNBUFFERED=1
WORKDIR /opt/research
CMD ["python", "/opt/research/supervisor.py"]

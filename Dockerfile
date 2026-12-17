ARG TUNNEL_VERSION=latest
FROM ghcr.io/openai/tunnel-client:${TUNNEL_VERSION} AS tunnel
# Engineering uses an independent conda environment so CAD/native libraries
# cannot change the main MCP/CUDA Python packages.
FROM mambaorg/micromamba:git-79bf814-ubuntu24.04 AS engineering
USER root
RUN micromamba create --yes --prefix /opt/engineering --override-channels \
    -c conda-forge -c timryanb/label/no_graphics \
    'python=3.10' 'numpy=1.26.4' 'scipy=1.11.4' 'pandas=2.2.3' \
    'matplotlib-base=3.8' 'cadquery=2.5.2' pip setuptools wheel \
    'timryanb/label/no_graphics::openvsp=3.41.0=py310_no_graphics_hdfb0524_100' \
    && micromamba clean --all --yes
RUN /opt/engineering/bin/python -m pip install --no-cache-dir --no-deps --no-build-isolation \
    'https://github.com/kegiljarhus/pyBEMT/archive/c5c7b6bb990f26e7fddafb8dca1199f1b5649bde.tar.gz'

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
RUN install -d -m 0755 /var/log/research
COPY --from=engineering /opt/engineering /opt/engineering
COPY engineering_smoke.py /opt/research/engineering_smoke.py
# Fail the build before replacing the live service if any dependency or
# representative operation is broken in the final runtime image.
RUN /opt/engineering/bin/python /opt/research/engineering_smoke.py --manifest /opt/research/engineering-manifest.json
COPY server.py supervisor.py service_logs.py /opt/research/
ENV HOME=/tmp PYTHONUNBUFFERED=1
WORKDIR /opt/research
CMD ["python", "/opt/research/supervisor.py"]

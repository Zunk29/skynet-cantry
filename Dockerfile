# syntax=docker/dockerfile:1.7
FROM node:22-bookworm-slim AS frontend
WORKDIR /ui
COPY frontend/package.json frontend/package-lock.json ./
RUN --mount=type=cache,target=/root/.npm npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim-bookworm AS app-deps

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HF_HOME=/home/skynet/.cache/huggingface \
    TORCH_HOME=/home/skynet/.cache/torch \
    PYANNOTE_METRICS_ENABLED=0

WORKDIR /app
RUN useradd --create-home --uid 10001 skynet \
    && mkdir -p /app/.local /home/skynet/.cache \
    && chown -R skynet:skynet /app /home/skynet/.cache

# Cache dependencies separately from frequently edited source.
COPY pyproject.toml /tmp/project/pyproject.toml
RUN --mount=type=cache,target=/root/.cache/pip \
    python -c "import tomllib,pathlib; p=tomllib.loads(pathlib.Path('/tmp/project/pyproject.toml').read_text()); pathlib.Path('/tmp/requirements.txt').write_text('\n'.join(p['project']['dependencies'] + p['project']['optional-dependencies']['postgres']))" \
    && pip install -r /tmp/requirements.txt

FROM app-deps AS stt-deps
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg libgomp1 libportaudio2 \
    && rm -rf /var/lib/apt/lists/*
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install torch==2.8.0 torchaudio==2.8.0 torchvision==0.23.0 --index-url https://download.pytorch.org/whl/cu128 \
    && python -c "import tomllib,pathlib; p=tomllib.loads(pathlib.Path('/tmp/project/pyproject.toml').read_text()); e=p['project']['optional-dependencies']; pathlib.Path('/tmp/stt-requirements.txt').write_text('\n'.join(e['audio'] + e['stt']))" \
    && pip install -r /tmp/stt-requirements.txt \
    && pip check
# CTranslate2 loads cuBLAS/cuDNN directly; the CUDA wheels already supply them.
ENV LD_LIBRARY_PATH=/usr/local/lib/python3.12/site-packages/nvidia/cublas/lib:/usr/local/lib/python3.12/site-packages/nvidia/cudnn/lib:/usr/local/lib/python3.12/site-packages/nvidia/cuda_runtime/lib:/usr/local/lib/python3.12/site-packages/torch/lib

FROM app-deps AS app
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*
RUN --mount=type=cache,target=/root/.cache/pip \
    python -c "import tomllib,pathlib; p=tomllib.loads(pathlib.Path('/tmp/project/pyproject.toml').read_text()); pathlib.Path('/tmp/signal-requirements.txt').write_text('\n'.join(p['project']['optional-dependencies']['signal']))" \
    && pip install -r /tmp/signal-requirements.txt
COPY --from=frontend /ui/dist ./frontend/dist
COPY src ./src
COPY scripts/init_database.py scripts/download_vosk.py ./scripts/
COPY examples ./examples
COPY audio-config.json pyproject.toml ./
RUN --mount=type=cache,target=/root/.cache/pip pip install --no-deps .
USER skynet
EXPOSE 8766 8787
CMD ["skynet-citations", "--host", "0.0.0.0", "--port", "8766"]

FROM stt-deps AS stt
COPY src ./src
COPY scripts/init_database.py scripts/download_vosk.py ./scripts/
COPY examples ./examples
COPY audio-config.json pyproject.toml ./
RUN --mount=type=cache,target=/root/.cache/pip pip install --no-deps .
USER skynet
EXPOSE 9000
CMD ["skynet-stt", "--host", "0.0.0.0", "--device", "cuda", "--model", "medium", "--batch-size", "1"]

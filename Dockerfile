# syntax=docker/dockerfile:1

FROM python:3.12-slim-bookworm AS builder

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /build
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN python -m pip install --prefix=/install .


FROM python:3.12-slim-bookworm AS runtime

LABEL org.opencontainers.image.title="Ollama Mirror" \
      org.opencontainers.image.description="Mirror the Ollama open model library and restore models offline" \
      org.opencontainers.image.source="https://github.com/kasp0r/ollama_mirror" \
      org.opencontainers.image.licenses="MIT"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp \
    OLLAMA_MIRROR_MIRROR_DIR=/data \
    OLLAMA_MIRROR_CONFIG_FILE=/data/config.toml \
    OLLAMA_MIRROR_API_HOST=0.0.0.0 \
    OLLAMA_MIRROR_API_PORT=8765 \
    OLLAMA_MIRROR_API_AUTH_REQUIRED=true \
    OLLAMA_MIRROR_WEBUI_ENABLED=true

ARG UID=1000
ARG GID=1000
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid ${GID} app \
    && useradd --uid ${UID} --gid ${GID} --home-dir /home/app --create-home app \
    && mkdir -p /data \
    && chown -R app:app /data

COPY --from=builder /install /usr/local

WORKDIR /data
VOLUME ["/data"]
USER app
EXPOSE 8765

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.environ['OLLAMA_MIRROR_API_PORT'] + '/health', timeout=3)"]

ENTRYPOINT ["ollama-mirror"]
CMD ["serve"]
# Build via make fork-build with the verified release image from release.env.
ARG UPSTREAM_IMAGE=scratch
FROM ${UPSTREAM_IMAGE} AS upstream

FROM ghcr.io/astral-sh/uv:0.12.10@sha256:2bb3ebca0a796a155094a27773d290c4b074572e6107f171d88d086682fd2500 AS uv
FROM upstream AS lint-tools
COPY --from=uv /uv /usr/local/bin/uv
COPY --from=ghcr.io/astral-sh/ruff:0.15.5@sha256:c500e162f655bd28b692a7087ef6b3a723aa7b9bde159f65c932fce78b605ccc /ruff /usr/local/bin/ruff
WORKDIR /work
HEALTHCHECK NONE

FROM node:22-bookworm-slim@sha256:bb1bfa8eeb0ecbb463fc52f1b689d147b73f53cc57ab6cf0d22eb27504e27070 AS dependencies
WORKDIR /app
COPY package.json package-lock.json ./
RUN --mount=type=cache,target=/root/.npm CYPRESS_INSTALL_BINARY=0 ONNXRUNTIME_NODE_INSTALL_CUDA=skip npm ci --force --no-audit --no-fund

FROM dependencies AS frontend-source
COPY scripts/ scripts/
COPY crypto/ crypto/
COPY src/ src/
COPY static/ static/
COPY backend/requirements-licenses.json backend/
COPY deploy/retention/torch-cpu.lock /tmp/
# The browser notices must reflect the CPU wheels in this image.
RUN --network=none node --input-type=module <<'JS'
import { readFileSync, writeFileSync } from 'node:fs'
const path = 'backend/requirements-licenses.json'
const notices = JSON.parse(readFileSync(path))
const pins = readFileSync('/tmp/torch-cpu.lock', 'utf8').matchAll(/^(torch\w*)==([\d.]+\+cpu)/gm)
for (const [, name, version] of pins) {
    notices.find(item => item.name === name).version = version
}
writeFileSync(path, JSON.stringify(notices, null, 1) + '\n')
JS
COPY *.config.* tsconfig.json CHANGELOG.md ./
# Reuse the matching release's wheels. The guard checks the Pyodide inputs.
COPY --from=upstream /app/build/pyodide/ static/pyodide/

FROM frontend-source AS frontend
ARG FRONTEND_HASH
RUN --network=none npm run crypto:verify && \
    APP_BUILD_HASH="${FRONTEND_HASH}" npm_package_version="$(node -p 'require("./package.json").version')" \
    node --max-old-space-size=12288 node_modules/vite/bin/vite.js build

FROM upstream AS runtime
WORKDIR /app/backend
COPY backend/requirements*.lock backend/requirements*.txt backend/requirements-licenses.json ./
COPY deploy/retention/torch-cpu.lock /tmp/
# The upstream image pairs an incompatible torchaudio with torch on ARM64.
# Use matching CPU wheels on the target host and exercise the native libraries.
# Let BuildKit serialize cache access even when a large wheel exceeds uv's lock timeout.
RUN --mount=from=uv,source=/uv,target=/bin/uv --mount=type=cache,target=/root/.cache/uv,sharing=locked \
    uv pip install --system --link-mode=copy --no-deps --require-hashes -r requirements.lock && \
    uv pip install --system --link-mode=copy --no-deps --require-hashes --index-url https://download.pytorch.org/whl/cpu -r /tmp/torch-cpu.lock && \
    pip check && python -c "import torch, torchaudio, torchvision, sentence_transformers, pyarrow; from datasets import load_dataset; from transformers import pipeline; print(torch.ones(3).sum())" && \
    rm -r /app/build /app/backend/open_webui
ENV DATA_RETENTION_DRY_RUN=true DATA_RETENTION_FORCE_DRY_RUN=true \
    EMBEDDING_MODEL_TRUST_REMOTE_CODE=false RERANKING_MODEL_TRUST_REMOTE_CODE=false \
    EMBEDDING_MODEL_AUTO_UPDATE=false RERANKING_MODEL_AUTO_UPDATE=false

# Test tools never enter the application image.
FROM runtime AS test-tools
RUN apt-get update && apt-get install -y --no-install-recommends postgresql chromium fonts-liberation && \
    rm -rf /var/lib/apt/lists/*
COPY backend/tests/requirements-retention.txt /tmp/
RUN --mount=type=cache,target=/root/.cache/pip pip install --disable-pip-version-check -r /tmp/requirements-retention.txt && pip check

FROM runtime AS application
COPY --from=frontend /app/build/ /app/build/
COPY --from=frontend /app/backend/requirements-licenses.json /app/backend/
COPY backend/open_webui/ /app/backend/open_webui/
COPY backend/start.sh /app/backend/
COPY package.json CHANGELOG.md /app/
ARG SOURCE_HASH
ARG SOURCE_REVISION
ARG UPSTREAM_COMMIT
ARG FORK_VERSION
ARG UPSTREAM_IMAGE
ENV WEBUI_BUILD_HASH=${SOURCE_REVISION}
LABEL org.opencontainers.image.revision="${SOURCE_REVISION}" \
      org.opencontainers.image.version="${FORK_VERSION}" \
      org.opencontainers.image.base.name="${UPSTREAM_IMAGE}" \
      org.opencontainers.image.source="https://github.com/daheym/open-webui" \
      retention.source="${SOURCE_HASH}" retention.upstream="${UPSTREAM_COMMIT}"
HEALTHCHECK --start-period=90s --interval=10s --timeout=5s --retries=6 CMD curl -fsS http://127.0.0.1:${PORT:-8080}/ready || exit 1

FROM test-tools AS tests
COPY --from=application /app/build/ /app/build/
COPY --from=application /app/backend/open_webui/ /app/backend/open_webui/
COPY backend/tests/ tests/
USER postgres
ENV HOME=/tmp
HEALTHCHECK NONE
CMD ["python", "tests/test_retention.py"]

FROM application

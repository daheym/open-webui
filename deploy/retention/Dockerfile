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
COPY deploy/retention/torch-cpu.lock deploy/retention/av-cpu.lock /tmp/
# The browser notices must reflect the CPU wheels in this image.
RUN --network=none node --input-type=module <<'JS'
import { readFileSync, writeFileSync } from 'node:fs'
const path = 'backend/requirements-licenses.json'
const notices = JSON.parse(readFileSync(path))
for (const lock of ['torch', 'av']) {
    const pins = readFileSync(`/tmp/${lock}-cpu.lock`, 'utf8').matchAll(/^(\w+)==(\S+)/gm)
    for (const [, name, version] of pins) {
        notices.find(item => item.name === name).version = version
    }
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

# Debian DSA-6714-1. Hashes from the signed trixie-security package lists.
# Remove these stages when both official base architectures contain the fix.
FROM scratch AS shadow-arm64
ADD --checksum=sha256:d3155608228bd2a3d671cab10854cf2e0ad610695098dab78724cf794499af97 \
    https://snapshot.debian.org/archive/debian-security/20261217T170000Z/pool/updates/main/s/shadow/passwd_4.17.5-0+deb13u1_arm64.deb /passwd.deb
FROM scratch AS shadow-amd64
ADD --checksum=sha256:35deae8ce611c865bc9fc88120d9e4eaa93e001324a1db8403adfec280ce693b \
    https://snapshot.debian.org/archive/debian-security/20261217T170000Z/pool/updates/main/s/shadow/passwd_4.17.5-0+deb13u1_amd64.deb /passwd.deb
FROM shadow-${TARGETARCH} AS shadow
ADD --checksum=sha256:3fb067d6e9491eb88024ed12f2356394c1ae60e6da50291830ec9bccb28bd798 \
    https://snapshot.debian.org/archive/debian-security/20261217T170000Z/pool/updates/main/s/shadow/login.defs_4.17.5-0+deb13u1_all.deb /login.defs.deb

# The audio router needs local files and seekable pipes. Debian FFmpeg also
# pulls in RIST and Mbed TLS (CVE-2026-115490). Build without network support.
# Hashes from trixie's signed package lists and the signed FFmpeg release.
FROM scratch AS lame-arm64
ADD --checksum=sha256:ed6063f2d913a3b0fcc3d77ee2f0866072635e7e689e8aca27df936cac2f4584 \
    https://snapshot.debian.org/archive/debian/20261217T170000Z/pool/main/l/lame/libmp3lame-dev_3.100-6+b3_arm64.deb /lame.deb
FROM scratch AS lame-amd64
ADD --checksum=sha256:2eecaa85c5d981cf7aa29a5db92d1f7e6f5de3cf7e1a275c59b61ffb07ab1d7c \
    https://snapshot.debian.org/archive/debian/20261217T170000Z/pool/main/l/lame/libmp3lame-dev_3.100-6+b3_amd64.deb /lame.deb
FROM lame-${TARGETARCH} AS audio-source
ADD --checksum=sha256:8155bdaf6640bfcec206d543a152832d1737a225eb64edf7d9e4f912f0f04bac \
    https://ffmpeg.org/releases/ffmpeg-8.1.4.tar.xz /ffmpeg.tar.xz

FROM upstream AS audio
WORKDIR /tmp/ffmpeg
RUN --mount=from=audio-source,target=/sources --network=none \
    dpkg -i /sources/lame.deb && tar -xJf /sources/ffmpeg.tar.xz --strip-components=1 && \
    ./configure --disable-autodetect --disable-network --disable-everything \
        --disable-doc --disable-debug --disable-x86asm --disable-ffplay \
        --extra-cflags='-fstack-protector-strong -D_FORTIFY_SOURCE=2' --extra-ldflags='-Wl,-z,relro,-z,now' \
        --enable-protocol=file,pipe,cache --enable-libmp3lame --enable-zlib \
        --enable-demuxer=aac,ac3,aiff,amr,ape,asf,au,avi,caf,dts,eac3,flac,flv,matroska,mov,mp3,mpegps,mpegts,ogg,pcm_s16le,wav,wv \
        --enable-parser=aac,aac_latm,ac3,dca,flac,mpegaudio,opus,vorbis \
        --enable-decoder='aac,aac_latm,ac3,alac,amrnb,amrwb,ape,dca,eac3,flac,mp1*,mp2*,mp3*,opus,pcm_*,speex,vorbis,wavpack,wma*' \
        --enable-encoder=libmp3lame,pcm_s16le --enable-muxer=mp3,wav \
        --enable-filter=aresample,aformat,anull,atrim && \
    make -j4 ffmpeg ffprobe && \
    install -D -t /out/bin ffmpeg ffprobe && \
    install -Dm644 COPYING.LGPLv2.1 /out/share/doc/ffmpeg/COPYING.LGPLv2.1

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
RUN --mount=from=shadow,target=/tmp/shadow --network=none \
    dpkg -Gi /tmp/shadow/*.deb && \
    dpkg --compare-versions "$(dpkg-query -W -f='${Version}' passwd)" ge 1:4.17.5-0+deb13u1 && \
    dpkg --compare-versions "$(dpkg-query -W -f='${Version}' login.defs)" ge 1:4.17.5-0+deb13u1
# CVE-2026-6653 also affects the copy in the upstream PyAV wheel. Keep the
# CPU override specific to the tested Python 3.12 image.
COPY deploy/retention/av-cpu.lock /tmp/
RUN --mount=from=uv,source=/uv,target=/bin/uv --mount=type=cache,target=/root/.cache/uv,sharing=locked \
    uv pip install --system --link-mode=copy --no-deps --require-hashes -r /tmp/av-cpu.lock && pip check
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
# Linux UAPI headers (CVE-2026-143060) and the compiler are build inputs only.
# Keep shared libraries used by native wheels even without Debian reverse dependencies.
RUN --network=none apt-mark manual libmariadb3 libgomp1 libmp3lame0 && \
    apt-get purge --no-download --auto-remove -y build-essential gcc linux-libc-dev ffmpeg librist4 libmbedcrypto16 libxml2 && \
    apt-get check && test ! -e /usr/include/linux/version.h && \
    test -z "$(dpkg-query -W -f='${Version}' linux-libc-dev librist4 libmbedcrypto16 libxml2 2>/dev/null)"
COPY --from=audio /out/ /usr/local/
RUN --network=none ffmpeg -version && ffprobe -version
COPY --from=frontend /app/build/ /app/build/
COPY --from=frontend /app/backend/requirements-licenses.json /app/backend/
COPY backend/open_webui/ /app/backend/open_webui/
COPY backend/start.sh /app/backend/
COPY package.json CHANGELOG.md /app/
# Do not let optional runtime installs bring back the Mbed TLS server
# (CVE-2026-116375). Check shared libraries bundled by wheels as well.
RUN --network=none --mount=type=bind,source=deploy/retention/verify_runtime.py,target=/tmp/verify_runtime.py \
    printf '%s\n' 'Package: libmbedtls* libmbedcrypto* libmbedx509* librist*' 'Pin: version *' 'Pin-Priority: -1' \
        > /etc/apt/preferences.d/local-media && python -B /tmp/verify_runtime.py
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

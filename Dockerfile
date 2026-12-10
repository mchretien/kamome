# syntax=docker/dockerfile:1.7
#
# kamome image: FastAPI app + KCC (Kindle Comic Converter), multi-arch (amd64/arm64).
#
# Stages:
#   css      Tailwind standalone CLI compiles the stylesheet (no Node.js)
#   kcc      KCC in its own virtualenv under /opt/kcc
#   builder  app dependencies + app installed with uv into /app/.venv
#   dev      tooling image used by compose.dev.yaml (tests, lint, typing, lockfile)
#   runtime  final, slim, non-root image

ARG PYTHON_IMAGE=python:3.13-slim-trixie
ARG UV_VERSION=0.13.13

FROM ghcr.io/astral-sh/uv:${UV_VERSION} AS uv

# ---------------------------------------------------------------------------
FROM --platform=$BUILDPLATFORM debian:trixie-slim AS css
ARG BUILDARCH
ARG TAILWIND_VERSION=4.3.5
ARG TAILWIND_SHA256_AMD64=e47695cee3f0d90623a91f3939b08bdee610eb5ad99340adff9d4145b284d6cc
ARG TAILWIND_SHA256_ARM64=ffcd0d21dbd7c605dc12743ff0c0b47debc963c86b399674084c1c8f2c96ecad
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl \
 && rm -rf /var/lib/apt/lists/*
RUN set -eux; \
    case "$BUILDARCH" in \
      amd64) asset=x64;   sum="$TAILWIND_SHA256_AMD64" ;; \
      arm64) asset=arm64; sum="$TAILWIND_SHA256_ARM64" ;; \
      *) echo "unsupported build arch $BUILDARCH" >&2; exit 1 ;; \
    esac; \
    curl -fsSL -o /usr/local/bin/tailwindcss \
      "https://github.com/tailwindlabs/tailwindcss/releases/download/v${TAILWIND_VERSION}/tailwindcss-linux-${asset}"; \
    echo "${sum}  /usr/local/bin/tailwindcss" | sha256sum -c -; \
    chmod +x /usr/local/bin/tailwindcss
WORKDIR /src
COPY src/kamome/web/styles ./styles
COPY src/kamome/web/templates ./templates
RUN tailwindcss -i styles/app.css -o /out/app.css --minify

# ---------------------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS kcc
# Pinned to the upstream commit that removed the PySide6 (Qt) import from the
# CLI (ciromattia/kcc#1546). v13.0.4, the latest tag, still needs PySide6.
# Bump to the next release tag once published.
ARG KCC_REF=73f87a192b54f9e6497f38ef2c4f135d7880d795
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1
COPY docker/kcc-requirements.txt /tmp/kcc-requirements.txt
RUN set -eux; \
    python -m venv /opt/kcc; \
    /opt/kcc/bin/pip install --only-binary=:all: -r /tmp/kcc-requirements.txt; \
    python - "$KCC_REF" <<'PY'
import io, sys, tarfile, urllib.request
ref = sys.argv[1]
url = f"https://github.com/ciromattia/kcc/archive/{ref}.tar.gz"
with urllib.request.urlopen(url, timeout=120) as resp:  # noqa: S310
    data = resp.read()
tarfile.open(fileobj=io.BytesIO(data)).extractall("/opt/kcc-src", filter="data")
PY
RUN set -eux; \
    mv /opt/kcc-src/kcc-* /opt/kcc/app; \
    rm -rf /opt/kcc/app/gui /opt/kcc/app/icons /opt/kcc/app/images /opt/kcc/app/translations \
           /opt/kcc/app/kindlegen /opt/kcc-src \
           /opt/kcc/bin/pip* /opt/kcc/lib/python3.13/site-packages/pip*
COPY --chmod=755 docker/kcc-c2e /opt/kcc/bin/kcc-c2e

# ---------------------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS builder
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_PYTHON=python3.13
WORKDIR /app
COPY pyproject.toml uv.lock README.md LICENSE ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project
COPY src ./src
COPY --from=css /out/app.css ./src/kamome/web/static/css/app.css
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-editable

# ---------------------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS dev
COPY --from=uv /uv /uvx /usr/local/bin/
ENV UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_PYTHON=python3.13 \
    UV_PROJECT_ENVIRONMENT=/opt/venv UV_CACHE_DIR=/opt/uv-cache
WORKDIR /app

# ---------------------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS runtime
ARG APP_UID=1000
ARG APP_GID=1000
RUN set -eux; \
    apt-get update; \
    # calibre: EPUB -> AZW3 for USB copies to a Kindle (kindlegen has no Linux build).
    apt-get install -y --no-install-recommends 7zip calibre; \
    # Its Debian package also pulls in ~750 MB that EPUB -> AZW3 never loads
    # (checked by tracing every library a real KCC + AZW3 conversion opens):
    # the Qt web engine, GPU drivers (LLVM/mesa), video codecs, text-to-speech
    # and scientific Python. Drop them; nothing installs packages afterwards.
    unused="$(dpkg-query -W -f '${Package}\n' | grep -E \
      -e 'webengine' -e '^libllvm[0-9]+$' -e '^mesa-libgallium$' -e '^libz3-' \
      -e '^python3-(scipy|sympy|mpmath)$' -e '^unicode-data$' \
      -e '^libqt6(multimedia|quick|qml)' -e '^python3-pyqt6\.(qtmultimedia|qtquick|qtqml)' \
      -e '^lib(avcodec|avformat|avutil|swscale|swresample|postproc|avfilter|avdevice)[0-9]+$' \
      -e '^lib(x264|x265|codec2|svtav1enc|aom|rav1e|vpx|openmpt)[-0-9.]' \
      -e '^libspa-0\.2-modules$')"; \
    dpkg --purge --force-depends $unused; \
    rm -rf /var/lib/apt/lists/* /usr/share/doc/* /usr/share/man/* /usr/share/info/*; \
    groupadd --gid "$APP_GID" kamome; \
    useradd --uid "$APP_UID" --gid "$APP_GID" --no-create-home --home-dir /data \
            --shell /usr/sbin/nologin kamome; \
    mkdir -p /data /suwayomi-downloads; \
    chown "$APP_UID:$APP_GID" /data

COPY --from=kcc /opt/kcc /opt/kcc
COPY --from=builder /app/.venv /app/.venv

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    KAMOME_DATA_DIR=/data \
    KAMOME_KCC=/opt/kcc/bin/kcc-c2e

USER kamome
WORKDIR /data
EXPOSE 8080
VOLUME ["/data"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=4)"]

ENTRYPOINT ["kamome"]
CMD ["serve"]

LABEL org.opencontainers.image.title="kamome" \
      org.opencontainers.image.description="Self-hosted manga-to-Kindle pipeline" \
      org.opencontainers.image.licenses="MIT"

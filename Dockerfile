# The Alpine release the base image is built from. Used only to restore
# apk-tools into it (see the COPY below); `apk` itself resolves packages from
# the base's own /etc/apk/repositories, so this selects the apk *binary* and
# not the package set.
ARG ALPINE_BRANCH=3.25

# Source of a working `apk`, because the base deletes its own (see below).
FROM alpine:${ALPINE_BRANCH} AS apktools

# Deliberately unpinned: refresh-ytdlp.yml rebuilds daily off this tag so a new
# yt-dlp release reaches users without a manual bump. The trade-off is that the
# base can change under us (it dropped a preinstalled pip, moved to Python 3.14,
# and then deleted its package manager), so the install step below must not
# assume anything beyond python3.
FROM jauderho/yt-dlp:latest

# Restore apk-tools. The base removes the package manager from itself as a
# hardening step — jauderho/dockerfiles `fffd8137`, 2026-12-20 21:41, "Remove
# the package manager from final images" — by purging `apk-tools` in its own
# final layer. Nothing here changed: the base is unpinned on purpose (see the
# FROM above), so HomeTube picked the change up the moment it was published and
# every `apk` line below started exiting 127 with `apk: not found`. The image
# stopped building entirely on 2026-12-21, CI's docker-build included.
#
# Only two files are actually gone. The base still carries /etc/apk/keys, an
# /etc/apk/repositories pointing at the matching Alpine branch, and the whole
# /lib/apk/db — so handing it back /sbin/apk and libapk is enough for the
# installs below to resolve against the base's own database and repositories,
# exactly as they did before. /lib/apk/exec is purged too and apk expects it.
#
# If a future base changes Alpine branch, bump ALPINE_BRANCH above; a mismatched
# apk fails loudly at the first `apk add` rather than installing anything wrong.
COPY --from=apktools /sbin/apk /sbin/apk
COPY --from=apktools /usr/lib/libapk.so.* /usr/lib/
RUN mkdir -p /lib/apk/exec && apk --version

# Static labels (common to all builds)
LABEL org.opencontainers.image.title="HomeTube" \
    org.opencontainers.image.description="🎬 HomeTube is a simple web UI for videos downloading" \
    org.opencontainers.image.url="https://github.com/EgalitarianMonkey/hometube" \
    org.opencontainers.image.source="https://github.com/EgalitarianMonkey/hometube" \
    org.opencontainers.image.licenses="AGPL-3.0-or-later"

# Dynamic yt-dlp version label - will be set by build args
ARG YTDLP_VERSION
LABEL io.hometube.ytdlp.version="${YTDLP_VERSION}"

# Work around an inconsistent upstream index, so the install below can stay
# strict. Alpine is mid-split on CPython's `_dbm` module: `python3-ndbm` has
# been bumped to -r2 and claims
# /usr/lib/python3.14/lib-dynload/_dbm.cpython-314-x86_64-linux-musl.so, while
# `python3` is still -r1 and still owns that file. apk refuses to overwrite a
# file owned by another package, and that is a hard error, so the entire image
# stopped building on 2026-11-24:
#   ERROR: python3-ndbm-3.14.10-r2: trying to overwrite
#   usr/lib/python3.14/lib-dynload/_dbm...so owned by python3-3.14.10-r1
# Nothing here changed to cause it — the base is unpinned on purpose (see the
# FROM above), so it resolves against whatever the index holds today. The two
# packages carry the same extension module built for the same 3.14.10, so
# transferring ownership is safe.
#
# `--force-overwrite` is deliberately scoped to this one package instead of
# being passed to the install below: everything else keeps apk's file-ownership
# checks, and a *different* collision will still fail the build loudly. Drop
# this line once the index is self-consistent again.
RUN apk add --no-cache --force-overwrite python3-ndbm

# Minimal runtime deps
RUN apk add --no-cache tini ca-certificates curl deno

# Pip/Streamlit/runtime ergonomics.
#
# Streamlit reads one environment variable per config option, and the name is
# always STREAMLIT_<SECTION>_<OPTION>: `server.headless` is
# STREAMLIT_SERVER_HEADLESS, `browser.gatherUsageStats` is
# STREAMLIT_BROWSER_GATHER_USAGE_STATS. A name matching no option is read by
# nothing and reports nothing — STREAMLIT_HEADLESS sat on the line below and was
# ignored by every container this image ever started. The CMD passes
# --server.headless=true as well, which is why the omission was invisible.
# tests/test_docker_contract.py now checks every STREAMLIT_* name in the tree.
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_BREAK_SYSTEM_PACKAGES=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    STREAMLIT_BROWSER_GATHER_USAGE_STATS=false \
    STREAMLIT_SERVER_HEADLESS=true

WORKDIR /app

# Copy project metadata early for layer caching
COPY pyproject.toml ./

# One single RUN via Dockerfile heredoc (requires BuildKit)
RUN <<'BASH'
set -eux
# Temporary build deps (watchdog may need a build on musllinux/aarch64).
# py3-pip is one of them: no interpreter in the base image carries a pip.
apk add --no-cache --virtual .build-deps build-base python3-dev py3-pip

# The base image currently puts a uv-built virtualenv first on PATH, and that
# venv holds no pip of its own. So drive every install from the system pip and
# aim it at whichever interpreter PATH resolves to: HomeTube then lands in the
# very environment CMD runs in, venv or not. "pip --python" needs no pip on the
# target, and PIP_BREAK_SYSTEM_PACKAGES covers the case where that target turns
# out to be the system interpreter.
TARGET_PY="$(command -v python3)"
SITE_DIR="$("$TARGET_PY" -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')"

/usr/bin/python3 -m pip --python "$TARGET_PY" install --no-cache-dir \
    --only-binary=:all: --no-binary=watchdog --no-compile ".[docker]"

# Remove heavy optional deps not needed by HomeTube.
# (Add pydeck to the list to also drop Streamlit's deck.gl maps support.)
for pkg in pyarrow; do
    if "$TARGET_PY" -c "import importlib.util, sys; sys.exit(0 if importlib.util.find_spec('$pkg') else 1)"; then
        /usr/bin/python3 -m pip --python "$TARGET_PY" uninstall -y "$pkg"
    fi
done

# Prune Python bloat
find "$SITE_DIR" -type d -name "__pycache__" -prune -exec rm -rf {} +
# Test suites only, matched by exact name. A suffix match also took
# pandas/_testing, which `import pandas` itself loads, so pandas could not be
# imported in the image at all.
find "$SITE_DIR" -type d \( -name tests -o -name test \) -prune -exec rm -rf {} +
find "$SITE_DIR" -type f -name '*.pyi' -delete

# Drop build deps before committing the layer
apk del .build-deps

# A base that shifts under us, or a prune that cuts too deep, must break the
# build here, not at runtime
"$TARGET_PY" -c 'import streamlit, pandas'
yt-dlp --version
BASH

# App code
COPY app/ ./app/
COPY .streamlit/ /app/.streamlit/
# Copy favicon for page icon
COPY docs/icons/favicon.svg /app/docs/icons/favicon.svg

# Folders + non-root user
RUN <<'BASH'
set -eux
mkdir -p /data/videos /data/tmp /config
addgroup -g 1000 streamlit
adduser -D -s /bin/sh -u 1000 -G streamlit streamlit
chown -R streamlit:streamlit /app /data /config
BASH

USER streamlit

EXPOSE 8501
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=5 \
    CMD wget -qO- http://127.0.0.1:8501/_stcore/health || exit 1

ENTRYPOINT ["/sbin/tini","--"]
CMD ["python","-m","streamlit","run","app/main.py","--server.headless=true","--server.address=0.0.0.0","--server.enableCORS=false","--server.enableXsrfProtection=false"]
# syntax=docker/dockerfile:1
# The proposer sandbox image (#41). `python -m autoresearch.proposers image`
# assembles the build context (scb-check at the pinned commit, the scorer
# modules preflight imports, the stores' scb-check excludes) and passes the
# pinned versions as build arguments; do not build this file by hand.
#
# No Python source reaches the final image: the standard library and the
# virtual environment are compiled to sourceless bytecode and their .py
# files deleted in the layer that creates them. Several held-out clean
# projects are standard-library modules or common packages, so their
# sources must not be readable in a sandbox (`check` verifies it).
FROM ghcr.io/astral-sh/uv:0.9.12 AS uv

# Python 3.12 from Ubuntu 24.04 (OpenShell's default base, by digest),
# standard library as bytecode only.
FROM nvcr.io/nvidia/base/ubuntu:24.04@sha256:8b39ffabffe34dbd03644f0d92e82587681bca5ced1cf762a9c9d6523e177b17 AS python
USER root
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && python3 -m compileall -q -b -j 0 /usr/lib/python3.12 /usr/lib/python3/dist-packages \
 && find / -xdev \( -name '*.py' -o -name '__pycache__' \) -prune -exec rm -rf {} + \
 && rm -rf /tmp/* /root/.cache

# scb-check at the pinned commit of main, with ast-grep from its Python
# package, in /opt/venv; then the preflight modules; then bytecode only.
FROM python AS venv
COPY --from=uv /uv /usr/local/bin/uv
COPY scb-check.tar /tmp/scb-check.tar
COPY autoresearch /tmp/autoresearch
RUN mkdir /tmp/src \
 && tar -xf /tmp/scb-check.tar -C /tmp/src \
 && cd /tmp/src \
 && UV_PROJECT_ENVIRONMENT=/opt/venv UV_PYTHON=/usr/bin/python3.12 \
    UV_PYTHON_DOWNLOADS=never UV_NO_CACHE=1 \
    uv sync --frozen --no-dev --no-editable \
 && site=/opt/venv/lib/python3.12/site-packages \
 && cp -R /tmp/autoresearch "$site/autoresearch" \
 # rich, a typer dependency, is a held-out clean project; preflight never
 # imports typer, so the package is removed rather than compiled.
 && rm -rf "$site"/rich "$site"/rich-*.dist-info \
 # The package's long description is the README, which names the benchmark.
 && for meta in "$site"/scb_check-*.dist-info/METADATA; do \
      sed -n '/^$/q;p' "$meta" > /tmp/METADATA && mv /tmp/METADATA "$meta"; \
    done \
 && /opt/venv/bin/python -m compileall -q -b -j 0 "$site" \
 && find /opt/venv \( -name '*.py' -o -name '*.pyi' -o -name '__pycache__' \) -prune -exec rm -rf {} +

FROM python
ARG TARGETARCH
ARG CLAUDE_CODE_VERSION
ARG CLAUDE_CODE_SHA512_ARM64
ARG CLAUDE_CODE_SHA512_X64

# Claude Code: the pinned version's native Linux binary from the npm
# registry, checked against the registry's SHA-512 integrity.
RUN set -eu; \
    apt-get update; \
    apt-get install -y --no-install-recommends curl; \
    case "$TARGETARCH" in \
      arm64) arch=arm64; integrity="$CLAUDE_CODE_SHA512_ARM64" ;; \
      amd64) arch=x64; integrity="$CLAUDE_CODE_SHA512_X64" ;; \
      *) echo "unsupported architecture $TARGETARCH" >&2; exit 1 ;; \
    esac; \
    curl -fsSL -o /tmp/claude.tgz \
      "https://registry.npmjs.org/@anthropic-ai/claude-code-linux-$arch/-/claude-code-linux-$arch-$CLAUDE_CODE_VERSION.tgz"; \
    expected="$(printf %s "$integrity" | base64 -d | od -An -tx1 | tr -d ' \n')"; \
    echo "$expected  /tmp/claude.tgz" | sha512sum -c -; \
    mkdir /tmp/claude; tar -xzf /tmp/claude.tgz -C /tmp/claude; \
    install -m 0755 /tmp/claude/package/claude /usr/local/bin/claude; \
    apt-get purge -y curl; apt-get autoremove -y; \
    rm -rf /var/lib/apt/lists/* /tmp/* /tmp/.[!.]* /root/.cache

COPY --from=venv /opt/venv /opt/venv
COPY scb-check.toml /opt/autoresearch/scb-check.toml
# The commands the brief names. Python runs isolated (-I): nothing from the
# working directory, the home directory or PYTHON* variables is imported.
# /usr/bin/sg stays the Linux group utility; scb-check falls back to the
# package's ast-grep next to Python.
RUN printf '#!/bin/sh\nexec /opt/venv/bin/python -I -m autoresearch.proposers.preflight "$@"\n' \
      > /usr/local/bin/preflight \
 && chmod 0755 /usr/local/bin/preflight \
 && ln -s /opt/venv/bin/ast-grep /usr/local/bin/ast-grep

USER 1000:1000
WORKDIR /sandbox

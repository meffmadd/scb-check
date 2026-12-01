# syntax=docker/dockerfile:1
# The proposer sandbox image (#41). `python -m autoresearch.proposers image`
# assembles the build context (scb-check at the pinned commit, the scorer and
# preflight code, the scb-check configuration of the stores) and passes the
# pinned versions as build arguments; do not build this file by hand.
FROM ghcr.io/astral-sh/uv:0.9.12 AS uv

# OpenShell's default sandbox base (Ubuntu 24.04, user 1000, Python 3.12).
FROM nvcr.io/nvidia/base/ubuntu:24.04@sha256:8b39ffabffe34dbd03644f0d92e82587681bca5ced1cf762a9c9d6523e177b17
ARG TARGETARCH
ARG CLAUDE_CODE_VERSION
ARG CLAUDE_CODE_SHA512_ARM64
ARG CLAUDE_CODE_SHA512_X64
USER root
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 python3-venv ca-certificates curl \
 && rm -rf /var/lib/apt/lists/*
COPY --from=uv /uv /usr/local/bin/uv

# Claude Code: the pinned version's native Linux binary from the npm
# registry, checked against the registry's SHA-512 integrity.
RUN set -eu; \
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
    rm -rf /tmp/claude /tmp/claude.tgz; \
    apt-get purge -y curl; apt-get autoremove -y

# scb-check at the pinned commit of main, with ast-grep from its Python
# package (`ast-grep-cli`). /usr/bin/sg stays the Linux group utility;
# scb-check falls back to the package's binary next to Python.
COPY scb-check.tar /tmp/scb-check.tar
RUN mkdir -p /opt/scb-check \
 && tar -xf /tmp/scb-check.tar -C /opt/scb-check \
 && rm /tmp/scb-check.tar \
 && cd /opt/scb-check \
 && UV_PYTHON=/usr/bin/python3 UV_PYTHON_DOWNLOADS=never \
    uv sync --frozen --no-dev --no-editable \
 && rm -rf /root/.cache/uv

# The scorer and the preflight tool, and the commands the brief names.
COPY autoresearch /opt/autoresearch/autoresearch
COPY scb-check.toml /opt/autoresearch/scb-check.toml
RUN printf '#!/bin/sh\nexport PYTHONPATH=/opt/autoresearch\nexec /opt/scb-check/.venv/bin/python -m autoresearch.proposers.preflight "$@"\n' \
      > /usr/local/bin/preflight \
 && chmod 0755 /usr/local/bin/preflight \
 && ln -s /opt/scb-check/.venv/bin/ast-grep /usr/local/bin/ast-grep \
 && /opt/scb-check/.venv/bin/python -m compileall -q /opt/autoresearch

ENV CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1 \
    DISABLE_AUTOUPDATER=1 \
    DISABLE_TELEMETRY=1 \
    DISABLE_ERROR_REPORTING=1
USER 1000:1000
WORKDIR /sandbox

FROM mcr.microsoft.com/devcontainers/python:1-3.12-bookworm

# The base image lists Yarn's apt repository, whose signing key has changed, so every
# `apt-get update` fails ("NO_PUBKEY 62D54FD4003F6525 ... is not signed"). That broke the
# sshd feature install on 2026-11-05. Yarn is not needed here, so drop that source.
# zstd is needed by the Ollama installer.
RUN (grep -rl yarnpkg /etc/apt/sources.list.d/ || true) | xargs -r rm -f \
    && apt-get update \
    && apt-get install -y --no-install-recommends zstd \
    && rm -rf /var/lib/apt/lists/*

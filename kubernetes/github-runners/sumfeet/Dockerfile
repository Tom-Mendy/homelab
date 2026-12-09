# syntax=docker/dockerfile:1.7

FROM ghcr.io/actions/actions-runner:2.338.2@sha256:6d0b2d80d80f143f77dcb676e50920100bbb547e39e883454d57f45ab8c31300

USER root

RUN apt-get update \
    && apt-get upgrade --yes \
    && apt-get install --yes --no-install-recommends git-lfs \
    && git lfs version \
    && rm -rf /var/lib/apt/lists/*

USER runner

LABEL org.opencontainers.image.title="SumFeet GitHub Actions runner" \
      org.opencontainers.image.description="ARC runner with Git LFS" \
      org.opencontainers.image.source="https://forgejo.tom-mendy.com/Tom-Mendy/homelab"

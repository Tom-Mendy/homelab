# syntax=docker/dockerfile:1.7

FROM ghcr.io/actions/actions-runner:2.339.0@sha256:10b27a808cadac719f97ba54e0aad3f97de2809fae33a9d7c0e7173147952359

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

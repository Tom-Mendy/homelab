FROM nousresearch/hermes-agent:v1.0.0@sha256:0e964bd756f03328d591d12e5457259fdc494f014defc800dfe36798f9d392a8

USER root

ARG DEBIAN_FRONTEND=noninteractive

ARG CRANE_VERSION=v0.22.1
ARG KUBECTL_VERSION=v1.34.3

RUN apt-get update \
    && apt-get install --no-install-recommends --yes \
        bash \
        build-essential \
        ca-certificates \
        curl \
        dnsutils \
        fd-find \
        file \
        git \
        jq \
        less \
        libffi-dev \
        libssl-dev \
        netcat-openbsd \
        openssh-client \
        pkg-config \
        procps \
        python3-dev \
        python3-venv \
        ripgrep \
        rsync \
        shellcheck \
        tree \
        unzip \
        zip \
    && ln -sf /usr/bin/fdfind /usr/local/bin/fd \
    && rm -rf /var/lib/apt/lists/* \
    && curl -fsSL "https://github.com/google/go-containerregistry/releases/download/${CRANE_VERSION}/go-containerregistry_Linux_x86_64.tar.gz" \
        | tar -xz -C /usr/local/bin crane \
    && chmod 0755 /usr/local/bin/crane \
    && curl -fsSL -o /usr/local/bin/kubectl "https://dl.k8s.io/release/${KUBECTL_VERSION}/bin/linux/amd64/kubectl" \
    && chmod 0755 /usr/local/bin/kubectl

ENV HOME=/opt/data \
    SHELL=/usr/bin/bash

USER 10000:10000
WORKDIR /opt/data

FROM golang:1.27.4-alpine@sha256:70bd7ddea8b6cbe5d6943cde279d6b67feb10cc924fb9100d1d8757c1575b280 AS build
WORKDIR /src
ADD --unpack=true https://github.com/aquasecurity/trivy-operator/archive/b40091af2bfba4c90b109fc0817d6c3f49bfc9a4.tar.gz /src/
WORKDIR /src/trivy-operator-b40091af2bfba4c90b109fc0817d6c3f49bfc9a4
# CVE-2026-95839 is fixed in containerd 2.4.2.
RUN go mod edit -require=github.com/containerd/containerd/v2@v2.4.2 \
    && CGO_ENABLED=0 go build -mod=mod -trimpath \
        -ldflags="-X main.version=0.36.1-containerd1 -X main.commit=b40091af2bfba4c90b109fc0817d6c3f49bfc9a4" \
        -o /trivy-operator ./cmd/trivy-operator

FROM mirror.gcr.io/aquasec/trivy-operator:0.36.1@sha256:8d1c9f2500bf88efc91d523588d91454e3d1effda595d0ae5c0cd2a0a2a37972
USER 0
RUN apk --no-cache upgrade
COPY --from=build /trivy-operator /usr/local/bin/trivy-operator
USER 10000

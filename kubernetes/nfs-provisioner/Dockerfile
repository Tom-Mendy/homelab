FROM golang:1.27.4-alpine@sha256:70bd7ddea8b6cbe5d6943cde279d6b67feb10cc924fb9100d1d8757c1575b280 AS build
ADD --unpack=true https://github.com/kubernetes-sigs/nfs-subdir-external-provisioner/archive/05abcf2e07f5f121e313f531c03bd5ccccbe6c9b.tar.gz /src/
WORKDIR /src/nfs-subdir-external-provisioner-05abcf2e07f5f121e313f531c03bd5ccccbe6c9b
RUN go mod edit \
        -replace=golang.org/x/crypto=golang.org/x/crypto@v0.55.0 \
        -replace=golang.org/x/net=golang.org/x/net@v0.62.0 \
        -require=golang.org/x/text@v0.41.0 \
        -replace=gopkg.in/yaml.v3=gopkg.in/yaml.v3@v3.0.1 \
    && CGO_ENABLED=0 go test -mod=mod ./cmd/... \
    && CGO_ENABLED=0 go build -mod=mod -trimpath -o /nfs-subdir-external-provisioner ./cmd/nfs-subdir-external-provisioner

FROM gcr.io/distroless/static-debian13@sha256:7f8dc7b7524fd10b4b855490a1837aacb4fb0be153f80e181c56902210f6a94f
COPY --from=build /nfs-subdir-external-provisioner /nfs-subdir-external-provisioner
ENTRYPOINT ["/nfs-subdir-external-provisioner"]

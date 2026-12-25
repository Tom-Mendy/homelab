FROM ghcr.io/cloudnative-pg/postgresql:19.0-standard-trixie@sha256:3cf030e4f55fe5cc8f1ca8b8cd8ae0de8f6a3e532500a6d6e4c13131e99f559c

USER 0
# CloudNativePG supplies the server certificate and key at runtime.
RUN apt-get purge -y dirmngr gnupg gnupg-l10n gpg gpg-agent gpgconf gpgsm \
    && rm -f /etc/ssl/private/ssl-cert-snakeoil.key /etc/ssl/certs/ssl-cert-snakeoil.pem
USER 26

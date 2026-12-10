FROM ubuntu:24.04@sha256:019e8eb29a85e74d64925745884f2ec79aa27e3feab36353d24656f4d6b89467

ARG NYMVPN_VERSION=2026.17.0
ARG NYMVPN_RELEASE=nym-vpn-v2026.17.0
ARG NYM_VPNC_SHA256=d11ae13fa6ada1bee6e03c2fe2daa1d44cad3402d7bc471087e334b4be4587c5
ARG NYM_VPND_SHA256=d4e468f918de7d4f9049c9ae443348bd90f2fc4eab4f4367477d5fcccf2b330d

ADD https://github.com/nymtech/nym-vpn-client/releases/download/${NYMVPN_RELEASE}/nym-vpnc_${NYMVPN_VERSION}_amd64.deb \
  /tmp/nym-vpnc.deb
ADD https://github.com/nymtech/nym-vpn-client/releases/download/${NYMVPN_RELEASE}/nym-vpnd_${NYMVPN_VERSION}_amd64.deb \
  /tmp/nym-vpnd.deb

RUN printf '%s  /tmp/nym-vpnc.deb\n%s  /tmp/nym-vpnd.deb\n' "${NYM_VPNC_SHA256}" "${NYM_VPND_SHA256}" | sha256sum -c - \
  && apt-get update \
  && apt-get install -y --no-install-recommends /tmp/nym-vpnc.deb /tmp/nym-vpnd.deb ca-certificates iproute2 sqlite3 \
  && rm -rf /var/lib/apt/lists/* /tmp/nym-vpn*.deb

ENV NYMVPN_ACCESS_CODE_FILE=/run/secrets/nymvpn/access-code

COPY entrypoint.sh /usr/local/bin/nymvpn-entrypoint
RUN chmod 0755 /usr/local/bin/nymvpn-entrypoint

ENTRYPOINT ["/usr/local/bin/nymvpn-entrypoint"]

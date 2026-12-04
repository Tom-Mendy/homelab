ARG BASE_IMAGE=scratch
FROM ${BASE_IMAGE}
ARG RUNTIME_USER
USER 0
RUN tdnf clean all \
    && tdnf -y upgrade curl-8.23.0-1.ph5 curl-libs-8.23.0-1.ph5 \
    && tdnf clean all
USER ${RUNTIME_USER}

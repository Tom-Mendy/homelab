ARG POSTGRES_IMAGE
FROM ${POSTGRES_IMAGE}

# Backup jobs invoke their shell directly and supply the required UID.
RUN test -x /usr/local/bin/gosu \
    && rm /usr/local/bin/gosu /usr/local/bin/docker-entrypoint.sh

ENTRYPOINT []
CMD ["pg_dump", "--version"]

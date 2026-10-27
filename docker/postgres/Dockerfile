FROM postgres:17.2

# pg_cron is not in the official image. It is installed from the PGDG
# repository the image already configures, pinned so results are reproducible.
ARG PG_CRON_VERSION=1.6.8-1.pgdg12+2
RUN apt-get update \
 && apt-get install -y --no-install-recommends "postgresql-17-cron=${PG_CRON_VERSION}" \
 && rm -rf /var/lib/apt/lists/*

COPY initdb/ /docker-entrypoint-initdb.d/

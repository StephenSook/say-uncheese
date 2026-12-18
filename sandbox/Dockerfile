# Sandbox image for OpenClaw helpers under OpenShell.
# Meets OpenClaw's custom image contract: /bin/sh, sleep, python3, GNU coreutils
# and findutils. No curl or wget. Runs as the non-root ubuntu user.
#
# Stage 1 builds two static musl binaries. Stage 2 installs a readable
# launcher and an execute-only renderer that starts with sealed memory.

FROM rust:1.100-alpine@sha256:68c96a48cf7f805dc474b7f73379b03b79753d9894bf35d2fbdfa5c59b06e8b0 AS worker
RUN apk add --no-cache musl-dev gcc
WORKDIR /src
COPY card-worker/Cargo.toml card-worker/Cargo.lock ./
COPY card-worker/src ./src
# Cargo.toml names its [[test]] targets, so the manifest only parses with them present.
COPY card-worker/tests ./tests
# Empty for production. insecure-http-for-tests exists only for the worker's own
# loopback tests; the picture leg in every image is HTTPS.
ARG WORKER_FEATURES=""
RUN cargo build --release --locked --bins ${WORKER_FEATURES:+--features "$WORKER_FEATURES"} \
 && for binary in card-worker card-sealed; do \
      cp target/release/$binary /$binary || exit 1; \
      headers="$(readelf -l /$binary)" || exit 1; \
      case "$headers" in *INTERP*) echo "$binary is not static" >&2; exit 1;; esac; \
    done

FROM nvcr.io/nvidia/base/ubuntu:24.04@sha256:83f1b064a50512287718d82b40a56aa22f8bf79d3031aa966cc82ae863bfa01d
USER root
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 ca-certificates \
 && rm -rf /var/lib/apt/lists/*
COPY --from=worker --chown=0:0 --chmod=0755 /card-worker /usr/local/libexec/say-uncheese/card-worker
COPY --from=worker --chown=0:0 --chmod=0711 /card-sealed /usr/local/libexec/say-uncheese/card-sealed

# Worker and access-skill configuration, root-owned and read-only. With no
# PICTURE_HOST neither file is written: the worker refuses to run
# (CONFIG_UNSAFE) and the access skill refuses to file a request, so a plain
# `docker build sandbox` still gives a working helper image for tests.
# The intake leg is plain HTTP to the gateway host, inspected by OpenShell
# (policy rule card_intake). The picture leg is HTTPS through OpenShell's own
# CA to a public host: OpenShell never lets an approved advisor proposal reach
# a private address, so the picture origin is public (docs: network rules,
# "Restrict Destination Addresses").
ARG INTAKE_BASE="http://host.openshell.internal:8091"
ARG PICTURE_HOST=""
ARG PICTURE_PORT="443"
ARG EXPECTED_SECCOMP_FILTERS="6"
ARG MAX_PICTURE_BYTES="10485760"
ARG TIMEOUT_SECONDS="45"
RUN install -d -o root -g root -m 0755 /etc/say-uncheese \
 && if [ -n "$PICTURE_HOST" ]; then \
      case "$PICTURE_HOST$PICTURE_PORT" in *[!a-z0-9.-]*) echo "PICTURE_HOST or PICTURE_PORT has an unsafe character" >&2; exit 1;; esac; \
      if [ "$PICTURE_PORT" = "443" ]; then base="https://$PICTURE_HOST"; else base="https://$PICTURE_HOST:$PICTURE_PORT"; fi; \
      printf '{"intake_base": "%s", "picture_base": "%s", "picture_ca": "/run/openshell-supervisor-ca/material/ca.crt", "expected_seccomp_filters": %s, "max_picture_bytes": %s, "timeout_seconds": %s}\n' \
        "$INTAKE_BASE" "$base" "$EXPECTED_SECCOMP_FILTERS" "$MAX_PICTURE_BYTES" "$TIMEOUT_SECONDS" \
        > /etc/say-uncheese/worker.json \
   && printf '{"worker_binary": "/usr/local/libexec/say-uncheese/card-worker", "picture_host": "%s", "port": %s}\n' \
        "$PICTURE_HOST" "$PICTURE_PORT" > /etc/say-uncheese/access.json \
   && chown root:root /etc/say-uncheese/worker.json /etc/say-uncheese/access.json \
   && chmod 0644 /etc/say-uncheese/worker.json /etc/say-uncheese/access.json; \
    fi

ENV TMPDIR=/tmp
USER ubuntu
WORKDIR /sandbox

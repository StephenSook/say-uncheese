# Sandbox image for OpenClaw helpers under OpenShell.
# Meets OpenClaw's custom image contract: /bin/sh, sleep, python3, GNU coreutils
# and findutils. No curl or wget. Runs as the non-root ubuntu user.
#
# Stage 1 builds the card worker as one static musl binary (measured in spike
# SP03: "not a dynamic executable", runs on this base). Stage 2 installs it
# execute-only (0711, root): spike SP08 measured that such a binary runs under
# Landlock and that the same uid cannot read its /proc files from exec onward.

FROM rust:1.100-alpine@sha256:68c96a48cf7f805dc474b7f73379b03b79753d9894bf35d2fbdfa5c59b06e8b0 AS worker
RUN apk add --no-cache musl-dev gcc
WORKDIR /src
COPY card-worker/Cargo.toml card-worker/Cargo.lock ./
COPY card-worker/src ./src
# Cargo.toml names its [[test]] targets, so the manifest only parses with them present.
COPY card-worker/tests ./tests
# Empty for production. The Mac loop test passes insecure-http-for-tests so the
# picture leg can use a plain-HTTP origin on the host.
ARG WORKER_FEATURES=""
RUN cargo build --release --locked ${WORKER_FEATURES:+--features "$WORKER_FEATURES"} \
 && cp target/release/card-worker /card-worker \
 && if readelf -l /card-worker | grep -q INTERP; then echo "card-worker is not static" >&2; exit 1; fi

FROM nvcr.io/nvidia/base/ubuntu:24.04@sha256:83f1b064a50512287718d82b40a56aa22f8bf79d3031aa966cc82ae863bfa01d
USER root
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 ca-certificates \
 && rm -rf /var/lib/apt/lists/*
COPY --from=worker --chown=0:0 --chmod=0711 /card-worker /usr/local/libexec/say-uncheese/card-worker

# Worker configuration, root-owned and read-only. With no PICTURE_BASE the
# config is not written and the worker refuses to run (CONFIG_UNSAFE), so a
# plain `docker build sandbox` still gives a working helper image for tests.
# The intake leg is plain HTTP to the gateway host, inspected by OpenShell
# (policy rule card_intake); the picture leg is TLS through OpenShell's own CA.
ARG INTAKE_BASE="http://host.openshell.internal:8091"
ARG PICTURE_BASE=""
ARG EXPECTED_SECCOMP_FILTERS="6"
ARG MAX_PICTURE_BYTES="10485760"
ARG TIMEOUT_SECONDS="20"
RUN install -d -o root -g root -m 0755 /etc/say-uncheese \
 && if [ -n "$PICTURE_BASE" ]; then \
      printf '{"intake_base": "%s", "picture_base": "%s", "picture_ca": "/run/openshell-supervisor-ca/material/ca.crt", "expected_seccomp_filters": %s, "max_picture_bytes": %s, "timeout_seconds": %s}\n' \
        "$INTAKE_BASE" "$PICTURE_BASE" "$EXPECTED_SECCOMP_FILTERS" "$MAX_PICTURE_BYTES" "$TIMEOUT_SECONDS" \
        > /etc/say-uncheese/worker.json \
   && chown root:root /etc/say-uncheese/worker.json \
   && chmod 0644 /etc/say-uncheese/worker.json; \
    fi

ENV TMPDIR=/tmp
USER ubuntu
WORKDIR /sandbox

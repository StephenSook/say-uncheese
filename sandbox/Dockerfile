# Sandbox image for OpenClaw helpers under OpenShell.
# Meets OpenClaw's custom image contract: /bin/sh, sleep, python3, GNU coreutils
# and findutils. No curl or wget. Runs as the non-root ubuntu user.
FROM nvcr.io/nvidia/base/ubuntu:24.04@sha256:83f1b064a50512287718d82b40a56aa22f8bf79d3031aa966cc82ae863bfa01d
USER root
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 ca-certificates \
 && rm -rf /var/lib/apt/lists/*
ENV TMPDIR=/tmp
USER ubuntu
WORKDIR /sandbox

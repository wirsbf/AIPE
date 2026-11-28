ARG BUILDER_BASE=debian:trixie-slim
FROM $BUILDER_BASE

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates debootstrap live-build xorriso \
    && rm -rf /var/lib/apt/lists/*

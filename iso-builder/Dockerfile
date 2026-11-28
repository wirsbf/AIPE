ARG BUILDER_BASE=debian:trixie-slim
FROM $BUILDER_BASE AS console

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates debootstrap live-build xorriso \
    && rm -rf /var/lib/apt/lists/*

FROM console AS gnome

WORKDIR /opt/aipe/deepseek-harness
COPY deepseek-harness/package.json deepseek-harness/package-lock.json ./
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl xz-utils \
    && rm -rf /var/lib/apt/lists/* \
    && curl -fsSL --retry 3 https://nodejs.org/dist/v24.19.0/node-v24.19.0-linux-x64.tar.xz -o /tmp/node.tar.xz \
    && echo '14b342e71204f811bde6153be8e04b62aef63c236fef92b55f9c83154b409647  /tmp/node.tar.xz' | sha256sum -c - \
    && mkdir /tmp/aipe-node \
    && tar -xJf /tmp/node.tar.xz -C /tmp/aipe-node --strip-components=1 \
    && PATH="/tmp/aipe-node/bin:$PATH" npm ci --omit=dev --ignore-scripts --no-audit --no-fund \
    && install -D -m 755 /tmp/aipe-node/bin/node bin/node \
    && rm -rf /tmp/aipe-node /tmp/node.tar.xz /root/.npm

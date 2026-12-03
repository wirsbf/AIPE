ARG BUILDER_BASE=debian:trixie-slim
FROM $BUILDER_BASE AS console

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates debootstrap live-build xorriso xz-utils \
    && rm -rf /var/lib/apt/lists/*

FROM $BUILDER_BASE AS harness-desktop

ENV PATH=/opt/node/bin:$PATH NODE_USE_ENV_PROXY=1 DSH_GATE_CONCURRENCY=4
RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential ca-certificates curl git \
        libasound2t64 libgbm1 libgtk-3-0t64 libnss3 libxss1 pkg-config python3 xz-utils \
    && rm -rf /var/lib/apt/lists/* \
    && curl -fsSL --retry 3 https://nodejs.org/dist/v24.22.3/node-v24.22.3-linux-x64.tar.xz -o /tmp/node.tar.xz \
    && echo '4f2b175a6d53a5c617a80dba2676238a0688cef28c6da4eba35c7d844e66fcfb  /tmp/node.tar.xz' | sha256sum -c - \
    && mkdir /opt/node \
    && tar -xJf /tmp/node.tar.xz -C /opt/node --strip-components=1 \
    && rm /tmp/node.tar.xz \
    && npm install --global --ignore-scripts --no-audit --no-fund pnpm@11.28.5

WORKDIR /harness
RUN commit=841f76d3c51966375ebed9b25512ebce4ac02079 \
    && git init -q \
    && git fetch --depth 1 https://github.com/deepseek-ai/deepseek-harness.git "$commit" \
    && git checkout -q --detach FETCH_HEAD \
    && test "$(git rev-parse HEAD)" = "$commit" \
    && CI=true pnpm install --frozen-lockfile

COPY deepseek-harness/linux-x64.patch /tmp/aipe-harness/
RUN git apply /tmp/aipe-harness/linux-x64.patch \
    && pnpm run build:artifacts --profile local
COPY deepseek-harness/package-linux.sh /tmp/aipe-harness/
COPY deepseek-harness/repair-bundle/ /tmp/aipe-harness/plugins/dsh-repair/
COPY deepseek-harness/repair-tool/ /tmp/aipe-harness/plugins/dsh-repair-tool/
RUN cp /tmp/aipe-harness/plugins/dsh-repair-tool/client.js /tmp/aipe-harness/plugins/dsh-repair/client.js \
    && sh /tmp/aipe-harness/package-linux.sh \
    && curl -fsSL --retry 3 https://github.com/wirsbf/dsh-ccsub/releases/download/v0.2.14/dsh-ccsub-0.2.14.tgz -o /tmp/dsh-ccsub.tgz \
    && echo 'd2defb2704af4c2fc2b3e3080cfc37ff8ab12f3dda82f595da66131e3f7eb4d3  /tmp/dsh-ccsub.tgz' | sha256sum -c - \
    && mkdir -p /opt/aipe/plugins \
    && mv /tmp/dsh-ccsub.tgz /opt/aipe/plugins/dsh-ccsub-0.2.14.tgz \
    && ln -sfn dsh-ccsub-0.2.14.tgz /opt/aipe/plugins/dsh-ccsub.tgz

FROM console AS gnome
COPY --from=harness-desktop /harness/apps/desktop/.desktop-build/targets/linux-x64/unsigned-artifacts/linux-unpacked/ /opt/aipe/deepseek-harness/
COPY --from=harness-desktop /opt/aipe/plugins/ /opt/aipe/plugins/

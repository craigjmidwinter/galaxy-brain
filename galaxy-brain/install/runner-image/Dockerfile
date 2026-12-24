# The lane image for gb's docker provider (galaxybrain/cloud/docker.py). WRITTEN, NOT YET BUILT.
#
# A lane container limits what one lane can reach on its host; it is not a sandbox against hostile code.
# A lane is not a node: this image holds no fleet identity, no peer credential, no Claude credential, no
# registry login and no git credential, and nothing in it logs in or clones.
#
# REVIEW BEFORE THE FIRST BUILD: a change that adds a package, a capability, a mount or a network is a
# security-boundary change. The lane's capabilities, mount, port and limits are set by the provider's
# `docker run` (docker.py run_argv), not here; this file sets the packages and the user.
#
# PINNING: the base is ubuntu:24.04 BY DIGEST (the OCI image index Docker Hub served for library/ubuntu:24.04,
# read 2026-12-10T17:40:57Z with an anonymous HEAD on registry-1.docker.io/v2/library/ubuntu/manifests/24.04);
# tests/test_runner_image.py accepts only `ubuntu:24.04@sha256:<64 hex>`. A new digest is a reviewed commit.
# gb comes from a 40-hex commit. Claude Code comes from ./claude-code: a committed package.json pinning an exact
# x.y.z and a package-lock.json carrying an sha512 integrity for every package, installed with
# `npm ci --ignore-scripts` (npm refuses a tarball whose hash differs; no package's install script runs). The
# CLAUDE_CODE_VERSION build arg must equal the version that package.json pins.
# The image is tagged gb-runner:<GB_SHA>, the only name cloud.json may give; the provider resolves that tag to
# its image ID (sha256:<64 hex>) with `docker inspect --type image` and starts the lane by that ID.
#
# Node.js is the official nodejs.org release v22.24.0 for linux-x64 (claude-code 2.1.341 needs node >= 22; Ubuntu's
# apt nodejs is 18 and is not installed). The builder puts the tarball in the context, fetched from
#   https://nodejs.org/dist/v22.24.0/node-v22.24.0-linux-x64.tar.gz
# and this file refuses it unless its sha256 is the one that release's SHASUMS256.txt
# (https://nodejs.org/dist/v22.24.0/SHASUMS256.txt, read 2026-12-10T17:55:13Z, its detached signature
# SHASUMS256.txt.sig verified against the nodejs/release-keys keyring, signer 5BE8A3F6C8A5C01D106C0AD820B1A390B168D356,
# listed as a releaser in nodejs/node's README) gives for it. Nothing is fetched by this file. A new version is a
# reviewed commit. linux-x64 only: the build refuses any other architecture.
#
# Build context: this directory's entrypoint.sh and claude-code/ beside ./gb, the gb tree unpacked from
# `git archive <GB_SHA>` (never a working tree, never a clone inside the build), and node-v22.24.0-linux-x64.tar.gz:
#   docker build --build-arg GB_SHA=<40 hex> --build-arg CLAUDE_CODE_VERSION=<x.y.z> -t gb-runner:<40 hex> <context>
FROM ubuntu:24.04@sha256:168a88cc61bdd95c8f871e3903d4e0a525e340c2b28a70dadd6d1503ecc7c391

ARG GB_SHA
ARG CLAUDE_CODE_VERSION
RUN echo "$GB_SHA" | grep -Eqx '[0-9a-f]{40}' || { echo "GB_SHA must be a full 40-hex commit" >&2; exit 1; }
RUN echo "$CLAUDE_CODE_VERSION" | grep -Eqx '[0-9]+\.[0-9]+\.[0-9]+' || { echo "CLAUDE_CODE_VERSION must be an exact x.y.z" >&2; exit 1; }

RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends ca-certificates git python3 tmux \
 && rm -rf /var/lib/apt/lists/*

# Node.js from the pinned official tarball, root-owned under /opt/node (the lane runs as 10001 and cannot change it).
# The tarball is bind-mounted read-only for this one step (BuildKit, as COPY --chmod below already needs), so no layer keeps it.
RUN --mount=type=bind,source=node-v22.24.0-linux-x64.tar.gz,target=/tmp/node.tar.gz \
    [ "$(dpkg --print-architecture)" = amd64 ] || { echo "the pinned Node.js tarball is linux-x64 only" >&2; exit 1; } \
 && echo "041b90ba23e6cdf953295aa9eb437e4eba1e161eb492d52b63c1860ae428a463  /tmp/node.tar.gz" > /tmp/node.sha256 \
 && sha256sum -c /tmp/node.sha256 \
 && rm -f /tmp/node.sha256 \
 && mkdir -p /opt/node \
 && tar -xzf /tmp/node.tar.gz -C /opt/node --strip-components=1 --no-same-owner \
 && chown -R root:root /opt/node \
 && ln -s /opt/node/bin/node /usr/local/bin/node \
 && [ "$(/usr/local/bin/node --version)" = v22.24.0 ]

RUN groupadd --gid 10001 lane && useradd --uid 10001 --gid 10001 --no-create-home --home-dir /work --shell /usr/sbin/nologin lane

# Claude Code from the committed lockfile, installed as the lane user into its own prefix (never root, never global),
# then handed to root so a lane cannot rewrite it:
# `npm ci` installs exactly the locked tree and checks each tarball against its sha512 integrity, and
# --ignore-scripts means no package's lifecycle script runs at build time. What --ignore-scripts skips is the
# wrapper's postinstall (install.cjs), whose one job is to put the platform's native binary in place of the
# bin/claude.exe stub; the RUN after this one does that by a fixed path instead, so no package code runs.
RUN install -d -o 10001 -g 10001 -m 0755 /opt/claude-code
COPY --chown=10001:10001 claude-code/package.json claude-code/package-lock.json /opt/claude-code/
RUN grep -Fq "\"@anthropic-ai/claude-code\": \"${CLAUDE_CODE_VERSION}\"" /opt/claude-code/package.json \
 || { echo "CLAUDE_CODE_VERSION must equal the version claude-code/package.json pins" >&2; exit 1; }
USER 10001:10001
RUN cd /opt/claude-code \
 && /opt/node/bin/npm ci --ignore-scripts --omit=dev --no-audit --no-fund --cache /tmp/gb-npm-cache \
 && rm -rf /tmp/gb-npm-cache
USER root
RUN case "$(dpkg --print-architecture)" in amd64) PLAT=linux-x64 ;; *) echo "linux-x64 only: no pinned Node.js or native Claude Code for this architecture" >&2; exit 1 ;; esac \
 && BIN="/opt/claude-code/node_modules/@anthropic-ai/claude-code-$PLAT/claude" \
 && test -f "$BIN" && chmod 0755 "$BIN" \
 && ln -s "$BIN" /usr/local/bin/claude \
 && chown -R root:root /opt/claude-code

COPY --chown=root:root gb/ /opt/gb/
COPY --chown=root:root --chmod=0755 entrypoint.sh /opt/gb-lane/entrypoint.sh
LABEL org.galaxybrain.gb-sha=$GB_SHA org.galaxybrain.claude-code-version=$CLAUDE_CODE_VERSION

USER 10001:10001
WORKDIR /work
ENTRYPOINT ["/opt/gb-lane/entrypoint.sh"]

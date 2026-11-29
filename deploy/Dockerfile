# Isabelle Pool Server image — ONE Dockerfile for every Isabelle version.
#
#   docker compose build isabelle-pool-server                                  # default version below
#   docker build -f deploy/Dockerfile --build-arg ISABELLE_VERSION=Isabelle2026-RC2 -t isabelle-pool-server:2026rc2 .   # a release candidate
#
# ISABELLE_VERSION is the distribution name (Isabelle2026, or a release
# candidate such as Isabelle2026-RC2; Isabelle2025-2 and earlier are not
# supported, see .env.example). Release candidates live in a per-RC website directory
# (website-<version>/dist/), final releases in dist/; both are tried, on the
# official host and on mirrors. A version builds only with its tarballs' SHA-256
# in deploy/isabelle_checksums.txt. Build context is the repo root.
#
# Isabelle 2026 notes:
#  - No system JDK and NEVER a JAVA_HOME: Isabelle 2026 resolves its own
#    bundled JDK (a foreign JAVA_HOME fails with "Unknown JAVA_HOME") and
#    compiles the Scala backend itself (`isabelle scala_build`, from
#    server/repl/etc/build.props). server/repl/build.gradle is IDE-only.
#  - Pin HOME=/root: Docker Desktop's BuildKit may run steps with the host
#    user's HOME, which makes Isabelle resolve an empty ISABELLE_HOME_USER.

# The base image by digest, so every build starts from the same image: the
# multi-arch index of python:3.12-slim (Python 3.12.16, Debian 13 "trixie") as
# of 2026-11-29, for x86_64 and arm64 alike. To move to a newer one, print the
# index digest and put it here with the date:
#   docker buildx imagetools inspect python:3.12-slim     # the "Digest:" line
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

# Default version = ISABELLE_VERSION in .env.example; docker-compose passes the
# value from .env as this build arg, deploy/native_setup.sh reads the same key.
ARG ISABELLE_VERSION=Isabelle2026
ARG GIT_REVISION=unknown

LABEL org.opencontainers.image.title="Isabelle Pool Server" \
      org.opencontainers.image.revision="${GIT_REVISION}" \
      isabelle-pool-server.isabelle_version="${ISABELLE_VERSION}"

ENV HOME=/root
WORKDIR /app

# System packages: ONE list shared with the native install
# (deploy/apt_packages.txt — fontconfig + a font are required even headless:
# Isabelle 2026's Build.build_store calls Isabelle_Fonts.init() on every
# session start and the JVM dies with "Fontconfig head is null" without them;
# --no-install-recommends would drop them, hence the explicit list).
COPY deploy/apt_packages.txt /tmp/apt_packages.txt
RUN apt-get update \
 && apt-get install -y --no-install-recommends $(sed -e 's/#.*//' /tmp/apt_packages.txt) \
 && rm -rf /var/lib/apt/lists/* /tmp/apt_packages.txt

# Download Isabelle BEFORE copying the source tree so this heavy, network-bound
# layer stays cached across code changes. Mirrors (and the speed-floor rule)
# come from deploy/isabelle_mirrors.txt, shared with the native install. Pick
# the tarball matching the BUILD architecture — running the x86-64 bundle under
# qemu on Apple Silicon made Isabelle 5-20x slower. The tarball must have the
# SHA-256 Isabelle publishes for it (deploy/isabelle_checksums.txt), or the
# build stops: a version with no line there, or a download that differs.
COPY deploy/isabelle_mirrors.txt deploy/isabelle_checksums.txt /tmp/
RUN mkdir -p /opt \
 && cd /opt \
 && case "$(uname -m)" in \
      aarch64|arm64) TARBALL="${ISABELLE_VERSION}_linux_arm.tar.gz" ;; \
      *)             TARBALL="${ISABELLE_VERSION}_linux.tar.gz" ;; \
    esac \
 && SHA256="$(sed -e 's/#.*//' /tmp/isabelle_checksums.txt | awk -v f="$TARBALL" '$2 == f { print $1 }')" \
 && if [ -z "$SHA256" ]; then \
      echo "ERROR: deploy/isabelle_checksums.txt has no SHA-256 for $TARBALL; add the one Isabelle publishes on its distribution page (see that file)" >&2; \
      exit 1; \
    fi \
 && for base in $(sed -e 's/#.*//' -e "s/VERSION/${ISABELLE_VERSION}/g" /tmp/isabelle_mirrors.txt); do \
      url="${base}/${TARBALL}"; \
      rm -f "$TARBALL"; \
      echo "==> trying $url"; \
      curl -fL --retry 2 --retry-connrefused --connect-timeout 20 \
           --speed-limit 1000000 --speed-time 30 -o "$TARBALL" "$url" && break ; \
    done \
 && test -s "$TARBALL" \
 && if ! echo "$SHA256  $TARBALL" | sha256sum -c --status -; then \
      echo "ERROR: $TARBALL from $url has SHA-256 $(sha256sum "$TARBALL" | cut -d' ' -f1), not the published $SHA256 (deploy/isabelle_checksums.txt); refusing it" >&2; \
      exit 1; \
    fi \
 && echo "==> $TARBALL: SHA-256 $SHA256, as published" \
 && tar -xf "$TARBALL" \
 && mv "${ISABELLE_VERSION}" isabelle \
 && rm -f "$TARBALL" /tmp/isabelle_mirrors.txt /tmp/isabelle_checksums.txt

ENV ISABELLE_HOME=/opt/isabelle
ENV PATH=$ISABELLE_HOME/bin:$PATH

# Python deps first (cached independently of source edits): the lock's runtime
# deps and the `mcp` extra (pylock.toml, from pyproject.toml by `python -m
# deploy.lock`), each pinned and checked against its hash by plain pip; the dev
# extra stays out of the image. The pip version is the one CI installs the lock with.
COPY pylock.toml /app/pylock.toml
RUN python -m pip install pip==26.3 \
 && python -m pip install -r /app/pylock.toml

COPY . /app/

# Normalise line endings for scripts that may come from a Windows checkout,
# register the REPL component (+ py4j/spliff contribs) with Isabelle, then let
# Isabelle compile the Scala backend (server/repl/lib/repl.jar) with its own
# bundled JDK — the same build `isabelle scala` would otherwise run lazily at
# the first gateway start, done here so compile errors fail the image build.
RUN find server/repl -type f \( -name "*.sh" -o -name "init" \) -exec sed -i 's/\r$//' {} \; \
 && chmod +x server/repl/Admin/init server/repl/Admin/*.sh \
 && ./server/repl/Admin/init \
 && isabelle scala_build

EXPOSE 8000

# Entrypoint: component re-registration into a (possibly stale) user volume →
# ML heap cap in the user settings → foreground API server. docker-compose
# sets the same command; `docker run` gets it by default.
CMD ["bash", "./server/repl/Admin/container_entrypoint.sh"]

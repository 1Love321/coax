# syntax=docker/dockerfile:1
# coax image. Everything that goes into it is pinned:
#   base image by digest, Debian packages from one snapshot.debian.org date,
#   Python packages by exact version and hash.

# python:3.13-slim-trixie (Python 3.13.18) resolved from Docker Hub on 2026-10-27.
FROM python:3.13-slim-trixie@sha256:b3575dcf816cdacc5292df77a6e3e59b8941631078373a045efa2ac1e9c5c3b2 AS base

# Debian snapshot date. Bump deliberately, together with the base image digest.
ARG DEBIAN_SNAPSHOT=20261026T000000Z

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

# Point apt at the fixed snapshot only. Snapshot Release files are past their
# Valid-Until date by design, so that check is turned off for this archive.
RUN set -eux; \
    rm -f /etc/apt/sources.list /etc/apt/sources.list.d/*; \
    printf '%s\n' \
      'Types: deb' \
      "URIs: http://snapshot.debian.org/archive/debian/${DEBIAN_SNAPSHOT}" \
      'Suites: trixie trixie-updates' \
      'Components: main non-free non-free-firmware' \
      'Signed-By: /usr/share/keyrings/debian-archive-keyring.pgp' \
      '' \
      'Types: deb' \
      "URIs: http://snapshot.debian.org/archive/debian-security/${DEBIAN_SNAPSHOT}" \
      'Suites: trixie-security' \
      'Components: main non-free non-free-firmware' \
      'Signed-By: /usr/share/keyrings/debian-archive-keyring.pgp' \
      > /etc/apt/sources.list.d/snapshot.sources; \
    printf '%s\n' \
      'Acquire::Check-Valid-Until "false";' \
      'Acquire::Retries "5";' \
      > /etc/apt/apt.conf.d/99snapshot

# ffmpeg, compiled from the official release (ffmpeg.org): only what coax uses, with the VAAPI and CUDA filters
# that keep the whole transcode on the GPU. Pinned by version and SHA-256.
# The NVIDIA headers set the oldest driver that works: 12.0 needs 520.56, 13.1 would need 610.
FROM base AS ffmpeg
ARG FFMPEG=9.1
ARG FFMPEG_SHA256=1a4d394ae63d190a526cd052eb4415c156b5c5e2df37efab41a7de0b8fde2433
ARG NV_HEADERS=12.0.16.1
ARG NV_HEADERS_SHA256=bfb3306f22c169fedcfc5489b344f414089eec796ffd528412677b0c872bc6e2
WORKDIR /build
RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends \
      ca-certificates clang gcc libc6-dev make nasm pkg-config xz-utils \
      libdav1d-dev libdrm-dev libfreetype-dev libharfbuzz-dev libva-dev libmp3lame-dev libx264-dev libx265-dev libzimg-dev; \
    python -c "import sys, urllib.request; [urllib.request.urlretrieve(u, f) for u, f in zip(sys.argv[1::2], sys.argv[2::2])]" \
      "https://ffmpeg.org/releases/ffmpeg-${FFMPEG}.tar.xz" ffmpeg.tar.xz \
      "https://github.com/FFmpeg/nv-codec-headers/releases/download/n${NV_HEADERS}/nv-codec-headers-${NV_HEADERS}.tar.gz" nv.tar.gz; \
    printf '%s\n' "$FFMPEG_SHA256  ffmpeg.tar.xz" "$NV_HEADERS_SHA256  nv.tar.gz" | sha256sum -c -; \
    mkdir ffmpeg nv; \
    tar xf ffmpeg.tar.xz -C ffmpeg --strip-components=1; \
    tar xf nv.tar.gz -C nv --strip-components=1; \
    make -C nv install PREFIX=/usr; \
    cd ffmpeg; \
    ./configure --prefix=/usr/local --disable-autodetect --disable-debug --disable-doc --disable-ffplay \
      --enable-gpl --enable-libx264 --enable-libx265 --enable-libmp3lame --enable-libdav1d --enable-libzimg --enable-libfreetype --enable-libharfbuzz \
      --enable-libdrm --enable-vaapi \
      --enable-ffnvcodec --enable-cuda --enable-cuda-llvm --enable-cuvid --enable-nvdec --enable-nvenc \
      || { tail -n 50 ffbuild/config.log; exit 1; }; \
    make -j"$(nproc)" ffmpeg ffprobe

FROM base
# GPU drivers for hardware transcoding:
#   Intel: intel-media-va-driver-non-free (iHD, Broadwell and newer, non-free) and i965-va-driver
#          (older Intel graphics). Both exist only for amd64, so they are installed there only.
#   AMD:   mesa-va-drivers (radeonsi VAAPI), every architecture.
#   NVIDIA: nothing to install; the NVIDIA Container Toolkit injects the driver libraries at run time.
# The lib* packages after vainfo are what the compiled ffmpeg links to.
RUN set -eux; \
    arch="$(dpkg --print-architecture)"; \
    extra=""; \
    if [ "$arch" = "amd64" ]; then extra="intel-media-va-driver-non-free i965-va-driver"; fi; \
    apt-get update; \
    apt-get install -y --no-install-recommends \
      ca-certificates tzdata \
      fonts-dejavu-core \
      mesa-va-drivers \
      tini \
      vainfo \
      libdav1d7 libdrm2 libfreetype6 libharfbuzz0b libmp3lame0 libva2 libva-drm2 libx264-164 libx265-215 libzimg2 \
      $extra; \
    apt-get dist-clean; \
    rm -rf /var/lib/apt/lists/*

COPY --from=ffmpeg /build/ffmpeg/ffmpeg /build/ffmpeg/ffprobe /usr/local/bin/

# Fail the build if this ffmpeg cannot drive Intel/AMD (VAAPI) or NVIDIA (NVENC) hardware encoders.
# Without this, a changed build would silently leave only CPU encoding.
RUN set -eux; \
    ffmpeg -hide_banner -version | head -1; \
    ffprobe -hide_banner -version | head -1; \
    encoders="$(ffmpeg -hide_banner -encoders)"; \
    echo "$encoders" | grep -q ' h264_vaapi '; \
    echo "$encoders" | grep -q ' h264_nvenc '; \
    echo "$encoders" | grep -q ' dca '; \
    for e in libx264 libx265 libmp3lame; do echo "$encoders" | grep -q " $e "; done; \
    filters="$(ffmpeg -hide_banner -filters)"; \
    for f in deinterlace_vaapi scale_vaapi bwdif_cuda scale_cuda drawtext zscale; do echo "$filters" | grep -q " $f "; done; \
    test -f /usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf   # the message on screen, app/screen.py

# cloudflared: coax runs Cloudflare Tunnel itself for remote access (Settings > Access > Tunnel).
# Pinned by version and SHA-256 per architecture; bump all three together.
ARG CLOUDFLARED=2026.11.2
RUN set -eux; \
    arch="$(dpkg --print-architecture)"; \
    case "$arch" in \
      amd64) sha=56f13335143ec0e22772963290683a84a04114a35ec64cbc794a4d39ff9bb8cf ;; \
      arm64) sha=04a7b7f08bce85d56b26ffe1fdbfbb21a074495a363d16f0783c40e25b5c5281 ;; \
      *) echo "unsupported architecture $arch"; exit 1 ;; \
    esac; \
    python -c "import sys, urllib.request; urllib.request.urlretrieve(sys.argv[1], sys.argv[2])" \
      "https://github.com/cloudflare/cloudflared/releases/download/${CLOUDFLARED}/cloudflared-linux-${arch}" \
      /usr/local/bin/cloudflared; \
    echo "$sha  /usr/local/bin/cloudflared" | sha256sum -c -; \
    chmod 0755 /usr/local/bin/cloudflared; \
    cloudflared --version

# NVIDIA Container Toolkit settings (read by the container runtime, not by coax): expose all GPUs and the
# driver libraries needed for NVENC/NVDEC. They do nothing on hosts without an NVIDIA GPU.
ENV NVIDIA_VISIBLE_DEVICES=all \
    NVIDIA_DRIVER_CAPABILITIES=compute,video,utility

WORKDIR /opt/coax

COPY requirements.txt ./
RUN pip install --require-hashes --no-deps --only-binary=:all: -r requirements.txt

# Non-root user coax (uid/gid 1000). "video" (GID 44 in Debian) is added here; the host's render group
# GID differs between systems, so docker-entrypoint.sh adds the group of /dev/dri/* at start, and any
# compose group_add GIDs are kept as well.
RUN set -eux; \
    groupadd --system --gid 1000 coax; \
    useradd --system --uid 1000 --gid coax --groups video \
      --home-dir /data --no-create-home --shell /usr/sbin/nologin coax; \
    mkdir -p /data; \
    chown coax:coax /data

COPY app ./app
COPY --chmod=0755 docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh

# No USER line on purpose. The container starts as root only so docker-entrypoint.sh can chown /data
# (Docker creates a missing ./data owned by root), then it drops to uid/gid 1000 with setpriv before
# starting coax. coax never runs as root. Running with compose "user: 1000:1000" also works; the
# entrypoint then skips the chown and just starts coax.
VOLUME ["/data"]
EXPOSE 7780

# The health check follows the port set in Settings (app/healthcheck.py reads it, 7780 by default).
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD ["python", "-m", "app.healthcheck"]

ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/docker-entrypoint.sh"]
CMD ["python", "-m", "app.main"]

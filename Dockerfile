FROM ghcr.io/home-assistant/base-ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
    shairport-sync icecast2 liquidsoap python3 python3-pil ffmpeg jq curl media-types dbus avahi-daemon \
    && rm -rf /var/lib/apt/lists/*

COPY setup.sh bridge.py art_proxy.py rtsp_run.sh rtsp_metadata.py /app/
COPY rootfs /
RUN chmod 755 /app/setup.sh /app/bridge.py /app/rtsp_run.sh \
    && find /etc/s6-overlay/s6-rc.d -name run -type f -exec chmod 755 {} + \
    && mkdir -p /run/aic
WORKDIR /app
# Keep the base image ENTRYPOINT /init; s6-rc runs all services.

FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
LABEL org.opencontainers.image.source="https://github.com/Bonzar/craft"
WORKDIR /opt/craft/visual
COPY --chown=10000:10000 payload/ ./
RUN chmod 0755 /opt/craft/visual \
    && find /opt/craft/visual/releases -type d -exec chmod 0755 {} + \
    && find /opt/craft/visual/releases -type f -exec chmod 0644 {} +
ENV HOME=/tmp PYTHONDONTWRITEBYTECODE=1 MEMORY_VISUAL_PORT=8829 MEMORY_VISUAL_STATE_ROOT=/opt/craft/visual
USER 10000:10000
EXPOSE 8829
ENTRYPOINT ["/usr/local/bin/python3", "-B", "/opt/craft/visual/asset-origin.py"]

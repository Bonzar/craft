FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
LABEL org.opencontainers.image.source="https://github.com/Bonzar/craft"
WORKDIR /opt/craft/base
COPY --chown=0:10000 payload/ ./
RUN sha256sum --quiet -c SHA256SUMS \
    && pip install --no-cache-dir --disable-pip-version-check --only-binary=:all: \
       -r prototypes/assertion_memory/requirements-mcp.txt \
       -r prototypes/assertion_memory/requirements-browser-api.txt \
    && chgrp 10000 /opt/craft/base \
    && chmod -R g+rX,go-w,o-rwx /opt/craft/base \
    && install -d -o 10000 -g 10000 -m 0700 /state
ARG RELEASE_TAG
ARG PAYLOAD_SHA256
ENV ASSERTION_RUNTIME_RELEASE=$RELEASE_TAG ASSERTION_RUNTIME_GENERATION=$PAYLOAD_SHA256
ENV HOME=/tmp PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
# The release packager stages these nonsecret files after verifying the payload.
COPY --chmod=0755 payload/craft-vless/vendor/codex payload/craft-vless/vendor/xray /usr/local/bin/
COPY --chmod=0755 payload/craft-vless/start-base.sh payload/craft-vless/codex-via-vless.sh /opt/craft/
COPY --chmod=0644 payload/craft-vless/validate-xray.py payload/craft-vless/vendor.lock /opt/craft/
RUN . /opt/craft/vendor.lock && printf '%s  %s\n' \
      "$CODEX_BINARY" /usr/local/bin/codex "$XRAY_BINARY" /usr/local/bin/xray | sha256sum -c
USER 10000:10000
EXPOSE 8891 8893
ENTRYPOINT ["/opt/craft/start-base.sh"]

FROM ubuntu:24.04@sha256:168a88cc61bdd95c8f871e3903d4e0a525e340c2b28a70dadd6d1503ecc7c391 AS runtime
ARG APT_SNAPSHOT=20261205T000000Z
RUN --mount=type=secret,id=apt_ca,required=true,mode=0444 \
    rm -f /etc/apt/sources.list.d/ubuntu.sources \
 && printf 'deb [signed-by=/usr/share/keyrings/ubuntu-archive-keyring.gpg] https://snapshot.ubuntu.com/ubuntu/%s/ noble main universe\n' "$APT_SNAPSHOT" > /etc/apt/sources.list \
 && printf 'deb [signed-by=/usr/share/keyrings/ubuntu-archive-keyring.gpg] https://snapshot.ubuntu.com/ubuntu/%s/ noble-updates main universe\n' "$APT_SNAPSHOT" >> /etc/apt/sources.list \
 && printf 'deb [signed-by=/usr/share/keyrings/ubuntu-archive-keyring.gpg] https://snapshot.ubuntu.com/ubuntu/%s/ noble-security main universe\n' "$APT_SNAPSHOT" >> /etc/apt/sources.list \
 && apt-get -o Acquire::https::CAInfo=/run/secrets/apt_ca -o APT::Update::Error-Mode=any update \
 && apt-get -o Acquire::https::CAInfo=/run/secrets/apt_ca install -y --no-install-recommends ca-certificates curl python3 iproute2 \
 && rm -rf /var/lib/apt/lists/*

FROM runtime AS codex
ARG APT_SNAPSHOT=20261205T000000Z
RUN --mount=type=secret,id=apt_ca,required=true,mode=0444 \
    apt-get -o Acquire::https::CAInfo=/run/secrets/apt_ca -o APT::Update::Error-Mode=any update \
 && apt-get -o Acquire::https::CAInfo=/run/secrets/apt_ca install -y --no-install-recommends bubblewrap=0.9.0-1ubuntu0.3 \
 && rm -rf /var/lib/apt/lists/* \
 && install -d /opt/craft/bin \
 && mv /usr/bin/bwrap /opt/craft/bin/bwrap \
 && chown 0:10000 /opt/craft/bin/bwrap \
 && chmod 0750 /opt/craft/bin/bwrap
COPY vendor.lock /opt/craft/vendor.lock
COPY --chmod=0755 vendor/codex launch.sh /opt/craft/bin/
RUN . /opt/craft/vendor.lock && echo "$CODEX_BINARY  /opt/craft/bin/codex" | sha256sum -c
ENV PATH=/opt/craft/bin:/usr/bin:/bin HOME=/state CODEX_HOME=/state
WORKDIR /work
USER 10000:10000
ENTRYPOINT ["/opt/craft/bin/launch.sh"]

FROM runtime AS xray
COPY vendor.lock /opt/craft/vendor.lock
COPY --chmod=0755 vendor/xray /usr/local/bin/xray
COPY --chmod=0644 validate-xray.py /opt/validate-xray.py
RUN . /opt/craft/vendor.lock && echo "$XRAY_BINARY  /usr/local/bin/xray" | sha256sum -c
USER 10000:10000
ENTRYPOINT ["/bin/sh","-ec","python3 /opt/validate-xray.py /run/private/xray.json; xray run -test -config /run/private/xray.json >/dev/null 2>&1; exec xray run -config /run/private/xray.json"]

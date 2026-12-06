FROM docker:29-cli@sha256:2e7e18e61525a6ea49792681dfcdcb0676a10c25ce66b876ff0ba47bd44dd102 AS docker_cli
FROM python:3.12-slim-bookworm@sha256:1475c4f5b6bcb7d35e57661d6f5d7429ec4041275633c15f2b49350ac898276d
COPY --from=docker_cli /usr/local/bin/docker /usr/bin/docker
RUN sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources \
    && apt-get -o APT::Update::Error-Mode=any update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
       libsodium23 openssh-client openssh-server \
    && ln -s /usr/local/bin/python3 /usr/bin/python3 \
    && rm -rf /var/lib/apt/lists/* /etc/ssh/ssh_host_*
COPY prototypes/assertion_memory/requirements-mcp.txt prototypes/assertion_memory/requirements-browser-api.txt /build/
RUN python3 -m pip install --no-cache-dir --only-binary=:all: --target /kit/deps \
    -r /build/requirements-mcp.txt -r /build/requirements-browser-api.txt cryptography==46.0.5 \
    && rm -rf /build

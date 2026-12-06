FROM ubuntu:24.04@sha256:b7521181b30c566b297c6b60a0a59124213353c05552c67c76285ffef2866486
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    ca-certificates docker.io libsodium23 openssh-client openssh-server python3 python3-cryptography python3-venv \
    && rm -rf /var/lib/apt/lists/* /etc/ssh/ssh_host_*
COPY prototypes/assertion_memory/requirements-mcp.txt prototypes/assertion_memory/requirements-browser-api.txt /build/
RUN python3 -m venv /build/venv && /build/venv/bin/pip install --no-cache-dir --only-binary=:all: \
    --target /kit/deps -r /build/requirements-mcp.txt -r /build/requirements-browser-api.txt \
    && rm -rf /build

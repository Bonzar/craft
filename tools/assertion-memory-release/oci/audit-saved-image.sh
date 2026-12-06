#!/usr/bin/env bash
set -euo pipefail
[[ $# == 1 ]]
recipe_dir=$(cd "$(dirname "$0")" && pwd)
base=docker.io/library/python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
AUDIT_GNUTLS_HASH=$(docker run --rm --network none --read-only --entrypoint sha256sum "$base" \
  /usr/lib/x86_64-linux-gnu/libgnutls.so.30.34.3 | cut -d ' ' -f1)
[[ "$AUDIT_GNUTLS_HASH" =~ ^[a-f0-9]{64}$ ]]
export AUDIT_GNUTLS_HASH
python3 "$recipe_dir/audit-local-image.py" "$1"

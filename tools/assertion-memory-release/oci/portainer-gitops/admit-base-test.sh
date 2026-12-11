#!/usr/bin/env bash
# Read-only structural admission for both ordinary and replayed Base TEST delivery.
set -euo pipefail
[[ $# == 1 && "${GITHUB_REPOSITORY:-}" == Bonzar/craft &&
   "${GITHUB_REF:-}" == refs/heads/main && "${GITHUB_REF_PROTECTED:-}" == true ]] || exit 1
here=$(cd -- "$(dirname -- "$0")" && pwd)
bash "$here/base-test-target.sh"
# advance.py independently validates the actual checked-out Git ref layout,
# service, monotonic version, single immutable digest and no-force readback.
bash "$here/verify-attested-base.sh" "$1"

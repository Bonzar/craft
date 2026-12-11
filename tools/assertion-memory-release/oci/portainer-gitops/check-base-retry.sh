#!/usr/bin/env bash
# Native retry of the Base deliver_test_git job; no ref writes here.
set -euo pipefail
[[ "${GITHUB_EVENT_NAME:-}" == pull_request &&
   "${GITHUB_RUN_ATTEMPT:-}" =~ ^([2-9]|[1-9][0-9]+)$ &&
   "${SOURCE_SHA:-}" =~ ^[a-f0-9]{40}$ && "$SOURCE_SHA" == "${GITHUB_SHA:-}" &&
   "${ORIGINAL_RELEASE_ID:-}" =~ ^[1-9][0-9]*$ &&
   "${IMAGE:-}" =~ ^ghcr[.]io/bonzar/assertion-memory@sha256:[a-f0-9]{64}$ ]] || exit 1
here=$(cd -- "$(dirname -- "$0")" && pwd)
tuple=$(bash "$here/verify-attested-base.sh" "${RELEASE_TAG:?}")
IFS=$'\t' read -r release_id source image receipt_digest <<< "$tuple"
[[ "$release_id" == "$ORIGINAL_RELEASE_ID" && "$source" == "$SOURCE_SHA" && "$image" == "$IMAGE" ]] || {
  echo "::error::Signed Base release does not match the original delivery job." >&2
  exit 1
}

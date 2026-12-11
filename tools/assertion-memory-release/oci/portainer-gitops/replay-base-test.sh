#!/usr/bin/env bash
# Reuses the ordinary Base signer/source policy; writes only the fixed TEST ref.
set -euo pipefail
[[ $# == 1 && "${GITHUB_REPOSITORY:-}" == Bonzar/craft &&
   "${GITHUB_REF:-}" == refs/heads/main && "${GITHUB_REF_PROTECTED:-}" == true &&
   "${GITHUB_EVENT_NAME:-}" == workflow_dispatch && "${GITHUB_RUN_ATTEMPT:-}" =~ ^[1-9][0-9]*$ &&
   "${GITHUB_SHA:-}" =~ ^[a-f0-9]{40}$ ]] || exit 1
here=$(cd -- "$(dirname -- "$0")" && pwd)
tag=$1
tuple=$(bash "$here/admit-base-test.sh" "$tag")
IFS=$'\t' read -r release_id source image receipt_digest <<< "$tuple"
git merge-base --is-ancestor "$source" "$GITHUB_SHA"
auth=$(printf 'x-access-token:%s' "${GH_TOKEN:?}" | base64 | tr -d '\n')
echo "::add-mask::$auth"
GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=http.https://github.com/.extraheader \
  GIT_CONFIG_VALUE_0="Authorization: Basic $auth" \
  python3 -B "$here/advance.py" base "$tag" "$source" "$image"

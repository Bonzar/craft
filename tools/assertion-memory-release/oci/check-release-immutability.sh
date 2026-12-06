#!/usr/bin/env bash
set -euo pipefail
[[ "$GITHUB_REPOSITORY" == Bonzar/craft ]]
: "${IMMUTABILITY_READ_TOKEN:?immutable releases cannot be verified}"
GH_TOKEN="$IMMUTABILITY_READ_TOKEN" gh api repos/Bonzar/craft/immutable-releases --jq .enabled | grep -Fxq true

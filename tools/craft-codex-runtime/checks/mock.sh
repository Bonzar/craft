#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
d=$(mktemp -d)
project=craft-mock-$(basename "$d" | tr '[:upper:].' '[:lower:]-')
export MOCK_IMAGE="$project:local"
compose=(docker compose -p "$project" -f mock.compose.yaml)
cleanup() {
  "${compose[@]}" down -v --remove-orphans >/dev/null 2>&1 || :
  docker image rm "$MOCK_IMAGE" >/dev/null 2>&1 || :
  rm -rf "$d"
}
trap cleanup EXIT
docker info --format '{{json .SecurityOptions}}' | grep -q '"name=rootless"'
mkdir "$d/vendor"
. ../image/vendor.lock
printf '%s  %s\n' "$XRAY_BINARY" ../image/vendor/xray | sha256sum -c
cp ../image/vendor/xray "$d/vendor/"
cp mock.Dockerfile "$d/Dockerfile"
cp mock.json "$d/mock.json"
cc -Wall -Wextra -Werror -static -o "$d/fixture" mock.c
docker build --network none -q -t "$MOCK_IMAGE" "$d"
"${compose[@]}" up -d xray target
"${compose[@]}" run --rm --no-deps probe on || { "${compose[@]}" logs --tail=20 xray target; exit 1; }
"${compose[@]}" stop xray
"${compose[@]}" run --rm --no-deps probe off

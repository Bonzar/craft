#!/usr/bin/env bash
# Run on a clean verification runner after an approved publication.
set -euo pipefail
[[ $# == 4 ]]
product=$1
reference=$2
source_sha=$3
release_tag=$4
case "$product" in
  base) package=assertion-memory ;;
  visual) package=assertion-memory-visual ;;
  *) echo "Unknown release product" >&2; exit 1 ;;
esac
[[ "$source_sha" =~ ^[a-f0-9]{40}$ ]]
[[ "$release_tag" =~ ^${package}-v[0-9]+\.[0-9]+\.[0-9]+$ ]]
prefix="ghcr.io/bonzar/$package@sha256:"
[[ "$reference" == "$prefix"* && "${reference#"$prefix"}" =~ ^[a-f0-9]{64}$ ]]
umask 077
anonymous=$(mktemp -d)
trap 'rm -rf -- "$anonymous"' EXIT
# Suppress automatic credential-helper discovery and discard inherited auth.
printf '%s\n' '{"auths":{"ghcr.io":{}}}' > "$anonymous/config.json"
unset DOCKER_AUTH_CONFIG
docker --config "$anonymous" pull --platform linux/amd64 "$reference"
docker --config "$anonymous" image inspect "$reference" |
  jq -e --arg ref "$reference" --arg sha "$source_sha" --arg version "$release_tag" '
    length == 1 and (.[0] |
      .Architecture == "amd64" and .Os == "linux" and
      (.RepoDigests | index($ref)) != null and
      .Config.Labels["org.opencontainers.image.revision"] == $sha and
      .Config.Labels["org.opencontainers.image.version"] == $version
    )' >/dev/null
printf 'Anonymous pull verified %s at source %s (%s)\n' "$reference" "$source_sha" "$release_tag"

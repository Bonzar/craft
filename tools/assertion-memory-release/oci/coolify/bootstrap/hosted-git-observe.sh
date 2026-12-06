#!/usr/bin/env bash
set -euo pipefail
test "${RUNNER_ENVIRONMENT:-}" = github-hosted
remote=https://github.com/Bonzar/craft.git
branch=refs/heads/codex/coolify-hosted-restore-smoke
head_after=$(git ls-remote "$remote" "$branch" | cut -f1)
test "$head_after" = "$FIXTURE_SHA"
test "$FIXTURE_SHA" != "$FIXTURE_DEPLOY_REV"
echo "Git branch remained at divergent HEAD $head_after"
test -z "$(docker ps -q --filter label=com.docker.compose.service=craft-git-branch-decoy)"
printf "{}\n" > runtime-observed.json
prefix=craft-git-
if test "$FIXTURE_TAG" = fixture-b; then prefix=craft-git-b-; fi
for component in base visual; do
  ref=$(jq -er --arg name "$component" '.[$name]' "$FIXTURE_EXPECTED_IMAGES")
  container=$(docker ps -q --filter "label=com.docker.compose.service=$prefix$component")
  [[ "$container" =~ ^[a-f0-9]{12,64}$ ]]
  test "$(docker inspect "$container" --format '{{.Config.Image}}')" = "$ref"
  actual=$(docker inspect "$container" --format '{{.Image}}')
  test "$actual" = "$(docker image inspect "$ref" --format '{{.Id}}')"
  test -z "$(docker port "$container")"
  endpoint=$(docker inspect "$container" --format '{{range .NetworkSettings.Networks}}{{println .IPAddress}}{{end}}' | awk 'NF {print; exit}')
  [[ "$endpoint" =~ ^[0-9.]+$ ]]
  status=$(curl --noproxy '*' -sS --retry 3 --retry-connrefused --max-time 5 -o /dev/null -w '%{http_code}' "http://$endpoint")
  test "$status" = 200
  running_ref=$(docker inspect "$container" --format '{{.Config.Image}}')
  jq --arg name "$component" --arg ref "$running_ref" '. + {($name): $ref}' runtime-observed.json > runtime-observed.next
  mv runtime-observed.next runtime-observed.json
  printf 'Git Application %s: %s image_id=%s private HTTP %s\n' "$component" "$ref" "$actual" "$status"
done

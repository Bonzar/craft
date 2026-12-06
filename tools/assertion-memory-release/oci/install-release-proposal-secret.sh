#!/usr/bin/env bash
set -euo pipefail
set +x

readonly repo=Bonzar/craft environment=configured-release-pr-proposal secret=CRAFT_RELEASE_PR_APP
if [[ $# != 1 || ! "$1" =~ ^[0-9]+$ ]]; then
  echo 'Usage: install-release-proposal-secret.sh APP_ID < protected-key.pem' >&2
  exit 2
fi

# Check the environment before consuming the private key on stdin.
gh api "repos/$repo/environments/$environment" --jq '.deployment_branch_policy.custom_branch_policies' |
  grep -qx true
gh api "repos/$repo/environments/$environment/deployment-branch-policies" --paginate |
  jq -es '[.[].branch_policies[] | [.type, .name]] == [["branch","main"]]' >/dev/null
gh api "repos/$repo/environments/$environment/secrets/public-key" --jq '.key_id' >/dev/null

jq -eRs --arg app_id "$1" '
  select(length <= 16384 and test("^-----BEGIN (RSA )?PRIVATE KEY-----\\r?\\n")
    and test("-----END (RSA )?PRIVATE KEY-----\\r?\\n?$"))
  | {app_id: $app_id, private_key: .}
' | GH_PROMPT_DISABLED=1 gh secret set "$secret" --repo "$repo" --env "$environment"

gh api "repos/$repo/environments/$environment/secrets/$secret" --jq '.name' |
  grep -Fx "$secret"

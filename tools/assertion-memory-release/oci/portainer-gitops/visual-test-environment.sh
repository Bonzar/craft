#!/usr/bin/env bash
set -euo pipefail
endpoint=repos/Bonzar/craft/environments/configured-release-visual-test-gitops
gh api "$endpoint" | jq -e '
  .name == "configured-release-visual-test-gitops" and
  (.id | type=="number" and .>0) and
  .deployment_branch_policy == {protected_branches:false,custom_branch_policies:true} and
  ([.protection_rules[] | select(.type=="required_reviewers")] |
    length==1 and .[0].prevent_self_review==true and
    (.[0].reviewers | type=="array" and length>0 and
      all(.[]; (.type=="User" or .type=="Team") and
        (.reviewer.id | type=="number" and .>0 and .==floor))))' >/dev/null
gh api --paginate --slurp "$endpoint/deployment-branch-policies?per_page=100" | jq -e '
  length==1 and .[0].total_count==1 and
  (.[0].branch_policies | length==1 and .[0].name=="main" and .[0].type=="branch")' >/dev/null

#!/usr/bin/env bash
set -euo pipefail
umask 077
root="$(git rev-parse --show-toplevel)"
cd "$root"
# This runs in PR validation and in the original immutable Release build;
# no deployment workflow/legacy signed producer prelude changes.
python3 -B -m unittest prototypes.assertion_memory.dual_http_test.Dual.test_personal_machine_full_registry_independent_of_sites_key
PYTHONPATH="$root/tools/assertion-memory-qa" python3 -B -m unittest test_browser_contract
sha="$(git rev-parse --verify HEAD)"
[[ "$sha" =~ ^[0-9a-f]{40}$ ]]
dest="${1:?absolute output directory required}"
[[ "$dest" == /* ]]
mkdir -p -- "$dest"
work="$(mktemp -d)"
trap 'rm -rf -- "$work"' EXIT
stage="$work/release"
mkdir -p "$stage"
hosted_runtime=(
  tools/assertion-memory-hosted-mcp/policy.py
  tools/assertion-memory-hosted-mcp/vm_relay.py
  tools/assertion-memory-hosted-mcp/private_host.py
  tools/assertion-memory-hosted-mcp/compile_functional_release.py
)
# Only exact non-secret operator files, not arbitrary contents of the hosted
# tree or a runtime key/config directory. The receiver does not execute them.
monium_operator_assets=(
  tools/assertion-memory-hosted-mcp/monium-trace-collector/assertion-monium-traces@.service
  tools/assertion-memory-hosted-mcp/monium-trace-collector/common.yaml
  tools/assertion-memory-hosted-mcp/monium-trace-collector/test.yaml
  tools/assertion-memory-hosted-mcp/monium-trace-collector/prod.yaml
  tools/assertion-memory-hosted-mcp/monium-trace-collector/logs-common.opt-in.json
  tools/assertion-memory-hosted-mcp/monium-trace-collector/logs-test.opt-in.json
  tools/assertion-memory-hosted-mcp/monium-trace-collector/logs-prod.opt-in.json
  tools/assertion-memory-hosted-mcp/monium-trace-collector/logs-application-auth.json
  tools/assertion-memory-hosted-mcp/monium-trace-collector/logs-source-manifest.json
  tools/assertion-memory-hosted-mcp/monium-trace-collector/render_dropins.py
)
hosted_release_files=("${hosted_runtime[@]}" "${monium_operator_assets[@]}")
# Committed application modules, not the repository/test/web source trees.
# Pin the Base runtime dependency lists explicitly.
application_runtime=(
  prototypes/assertion_memory/requirements-mcp.txt
  prototypes/assertion_memory/requirements-runtime.txt
  prototypes/assertion_memory/requirements-browser-api.txt
)
while IFS= read -r -d '' path; do
  case "$path" in
    */tests/*|*/test_*|*_test.py|*/experiments/*|*/offline_test_process.py) ;;
    prototypes/assertion_memory/db_adapters/postgres_migrations/[0-9][0-9][0-9][0-9]_*.sql)
      [[ "${path#prototypes/assertion_memory/db_adapters/postgres_migrations/}" =~ ^[0-9]{4}_[a-z0-9_]+[.]sql$ ]] || exit 1
      application_runtime+=("$path") ;;
    *.py) application_runtime+=("$path") ;;
  esac
done < <(git ls-tree -rz --name-only "$sha" -- prototypes/assertion_memory)
pg75_bootstrap=(
  tools/assertion-memory-qa/fixtures/pg75/roles.sql
  tools/assertion-memory-qa/fixtures/pg75/schema.sql
  tools/assertion-memory-qa/fixtures/pg75/schema-grants.sql
  tools/assertion-memory-qa/fixtures/pg75/review-grants.sql
  tools/assertion-memory-qa/fixtures/pg75/worker-grants.sql
  tools/assertion-memory-qa/fixtures/pg75/native-group-grants.sql
)
committed_runtime=("${application_runtime[@]}" "${hosted_release_files[@]}" "${pg75_bootstrap[@]}")
git archive "$sha" -- "${committed_runtime[@]}" | tar -x -C "$stage"
# Explicit marker from this committed tree, never a build flag or host marker.
browser_contract=tools/assertion-memory-qa/BASE_BROWSER_LISTENER_CONTRACT
if git cat-file -e "$sha:$browser_contract"; then
  [[ "$(git ls-tree "$sha" -- "$browser_contract" | cut -d ' ' -f 1)" == 100644 ]]
  git show "$sha:$browser_contract" > "$stage/BASE_BROWSER_LISTENER_CONTRACT"
fi
# Exact root-level entry points consumed by the installed PROD prepare hook.
# These operate only on the hook's temporary SQLite fixture, never the service DB.
prod_preflight=(synthetic_fixture.py smoke_local.py)
for helper in "${prod_preflight[@]}"; do
  git show "$sha:tools/assertion-memory-qa/$helper" > "$stage/$helper"
done
printf '%s\n' "$sha" > "$stage/REVISION"
# Only the already-verified GitHub Releases job can attach a canonical tag;
# PR/archive validation intentionally cannot produce an activatable HTTP identity.
if [[ "${GITHUB_EVENT_NAME:-}" == release ]]; then
  tag="${GITHUB_REF_NAME:?Base release tag required}"
  [[ "$GITHUB_REF" == "refs/tags/$tag" ]]
  [[ "$tag" =~ ^assertion-memory-v[0-9]+\.[0-9]+\.[0-9]+(-[A-Za-z0-9.-]{1,30})?$ ]]
  [[ "$(git rev-parse --verify "refs/tags/$tag^{commit}")" == "$sha" ]]
  printf '%s\n' "$tag" > "$stage/BASE_RELEASE_TAG"
fi
# Registered transport schema is compiled from this exact staged candidate.
(cd "$stage"; python3 -B -m prototypes.assertion_memory.release_catalog \
  --revision "$sha" --output "$stage/mcp-tool-schema.json")
test -s "$stage/mcp-tool-schema.json"
printf '%s\n' 'assertion-memory-synthetic-qa-v1' > "$stage/QA_PROFILE"
(cd "$stage"; find . -type l | grep . && exit 1; test -z "$(find . -type f \( -name '*.sqlite*' -o -name '*.db' -o -name '*.pem' -o -name '*.key' -o -name '*.env' \))"; find . -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum > "$work/manifest"; mv "$work/manifest" SHA256SUMS)
name="assertion-memory-qa-$sha.tar.gz"
# Stable file order and metadata independent of build runner UID.
tar --sort=name --mtime='@0' --owner=0 --group=0 --numeric-owner -C "$stage" -cf - . | gzip -n > "$dest/$name"
(cd "$dest"; sha256sum "$name" > "$name.sha256")
# Qualify through the shared receiver without rewriting the immutable bytes.
PYTHONPATH="$root/tools/assertion-memory-release:$root/tools/assertion-memory-qa" python3 - "$dest/$name" "$sha" "${committed_runtime[@]}" <<'PYQUAL'
from hashlib import file_digest
import json
from pathlib import Path, PurePosixPath
import os
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4
from assembly import inspect
from browser_contract import NAME, qualified
from base_payload import SPEC, read_manifest, validate
path,revision=Path(sys.argv[1]),sys.argv[2]
with path.open('rb') as archive:
    digest=file_digest(archive,'sha256').hexdigest()
def qualify(staged):
    key = validate(staged, revision, digest)
    expected = {PurePosixPath(name) for name in sys.argv[3:]}
    preflight = ("synthetic_fixture.py", "smoke_local.py")
    required = {PurePosixPath(name) for name in (
        "REVISION", "QA_PROFILE", "mcp-tool-schema.json", *preflight
    )}
    if (staged / "BASE_RELEASE_TAG").is_file():
        required.add(PurePosixPath("BASE_RELEASE_TAG"))
    manifest = read_manifest(staged)
    marked = subprocess.run(
        ["git", "cat-file", "-e", f"{revision}:tools/assertion-memory-qa/{NAME}"],
        check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    ).returncode == 0
    if qualified(staged, manifest, expected=marked):
        required.add(PurePosixPath(NAME))
    actual = set(manifest)
    if len(expected) != len(sys.argv[3:]) or actual != expected | required:
        raise ValueError("base_runtime_membership")
    for name in expected:
        committed = subprocess.check_output(["git", "show", f"{revision}:{name}"])
        if committed != (staged / name).read_bytes():
            raise ValueError("base_runtime_source_mismatch")
    for helper in preflight:
        committed = subprocess.check_output(["git", "show", f"{revision}:tools/assertion-memory-qa/{helper}"])
        if committed != (staged / helper).read_bytes():
            raise ValueError("base_prod_preflight_source_mismatch")
    # Exercise the root paths extracted from the actual archive as the PROD
    # prepare hook does. No checkout imports, production state or model calls.
    with TemporaryDirectory(prefix="base-prod-preflight-") as directory:
        database = str(Path(directory) / "synthetic-smoke.sqlite3")
        environment = os.environ.copy()
        environment.pop("PYTHONPATH", None)
        environment.pop("PYTHONHOME", None)
        for helper in preflight:
            subprocess.run(
                [sys.executable, "-B", helper, database],
                cwd=staged, env=environment, check=True, timeout=120,
            )
        # Exercise installed entrypoints without checkout imports or an inference provider.
        for name in tuple(environment):
            if name.startswith("ASSERTION_CAPTURE_APP_SERVER_") or name in (
                "CODEX_HOME", "ASSERTION_MEMORY_LOCAL_CAPTURE_QUERY_SESSION"
            ):
                environment.pop(name)
        unopened = Path(directory) / "unopened.sqlite3"
        service = {"db": str(unopened), "provider": "codex", "model": "gpt-6.2-sol",
                   "processing_session_ids": []}
        worker = [sys.executable, "-B", "-m", "prototypes.assertion_memory.mcp_server"]
        subprocess.run([*worker, "--worker-config-json", json.dumps(service)],
                       cwd=staged, env=environment, check=True, timeout=20)
        service.update(processing_session_ids=["package-fixture"], capture_app_server_session="package-fixture")
        config = Path(directory) / "http.json"
        config.write_text(json.dumps({"service": service, "public_host": "127.0.0.1:8793",
                                      "token_env_var": "PACKAGE_FIXTURE_TOKEN"}), encoding="utf-8")
        environment["PACKAGE_FIXTURE_TOKEN"] = str(uuid4())
        http = [sys.executable, "-B", "-m", "prototypes.assertion_memory.http_server"]
        for command in ([*http, "--config", str(config)],
                        [*worker, "--worker-config-json", json.dumps(service)]):
            refused = subprocess.run(command, cwd=staged, env=environment,
                                     capture_output=True, timeout=20)
            if (refused.returncode == 0 or unopened.exists()
                    or b"App Server capture requires ASSERTION_CAPTURE_APP_SERVER_BIN" not in refused.stderr):
                raise ValueError("packaged_capture_entry_admission")
        print("Packaged capture entrypoints: default CLI passed; unavailable opt-in refused before SQLite.")
    return key
inspect(path, digest, spec=SPEC, validate=qualify)
PYQUAL

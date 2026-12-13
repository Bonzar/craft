# Executed by the pinned, non-privileged TEST proof service.
set -eu
umask 022
scratch=$(mktemp -d /tmp/base-proof.XXXXXX)
trap 'rm -rf "$scratch"' EXIT
cd "$scratch"
printf '%s' "$CRAFT_RECEIPT" | base64 -d > craft-oci-receipt.json
printf '%s' "$CRAFT_MANIFEST" | base64 -d > oci-manifest.json
printf '%s' "$CRAFT_RECEIPT_BUNDLE" | base64 -d > receipt.bundle.jsonl
printf '%s' "$CRAFT_IMAGE_BUNDLE" | base64 -d > image.bundle.jsonl
printf '%s  %s\n' "$CRAFT_RECEIPT_SHA" craft-oci-receipt.json \
    "$CRAFT_IMAGE_SHA" oci-manifest.json | sha256sum -c - >/dev/null
curl --disable --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
    --connect-timeout 10 --max-time 90 --max-filesize 30000000 \
    'https://github.com/cli/cli/releases/download/v2.107.0/gh_2.107.0_linux_amd64.tar.gz' -o gh.tar.gz
printf '%s  %s\n' 3ff57ee1d323cf8ccb836f8fa4e59b9490aec0ebf596478e90f2ddd796bbb270 gh.tar.gz | sha256sum -c - >/dev/null
tar -xzf gh.tar.gz -O gh_2.107.0_linux_amd64/bin/gh > gh
chmod 0755 gh
./gh attestation trusted-root > trusted-root.jsonl
verify() {
    ./gh attestation verify "$1" --bundle "$2" --custom-trusted-root "$scratch/trusted-root.jsonl" \
        --repo Bonzar/craft --signer-workflow "Bonzar/craft/.github/workflows/$3" \
        --signer-digest "$CRAFT_SOURCE_SHA" --source-digest "$CRAFT_SOURCE_SHA" \
        --source-ref refs/heads/main --predicate-type https://slsa.dev/provenance/v1 \
        --deny-self-hosted-runners >/dev/null
}
verify craft-oci-receipt.json receipt.bundle.jsonl release-craft-service.yml
verify oci-manifest.json image.bundle.jsonl prepare-craft-release-image.yml
publish() {
    directory=$1
    name=$2
    mode=$3
    test "$(stat -c '%u:%a' "$directory")" = 0:755
    test ! -L "$directory/$name"
    if [ -e "$directory/$name" ]; then
        test -f "$directory/$name"
        test "$(stat -c '%u:%a:%h' "$directory/$name")" = "0:$mode:1"
        cmp -s "$name" "$directory/$name"
        return
    fi
    pending=$(mktemp "$directory/.pending.XXXXXX")
    if install -m "$mode" "$name" "$pending" && mv -T "$pending" "$directory/$name"; then return; fi
    rm -f "$pending"
    return 1
}
for file in craft-oci-receipt.json oci-manifest.json receipt.bundle.jsonl image.bundle.jsonl; do
    publish /release-proof "$file" 444
done
publish /release-trust gh 555
publish /release-trust trusted-root.jsonl 444

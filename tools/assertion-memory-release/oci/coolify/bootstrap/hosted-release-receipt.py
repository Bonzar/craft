"""Synthetic receipt contract. The registry of releases and attestation is a fixture."""
import fcntl
import hashlib
import json
from pathlib import Path
import re
import sys

REPO = "Bonzar/craft"
COMPONENTS = {"base", "visual"}


def asset_sha(raw):
    return hashlib.sha256(raw).hexdigest()


def accept(tag, release, raw, compose_commit, images, observation=None):
    def require(condition, message):
        if not condition:
            raise ValueError(message)

    require(release["immutable"] is True and release["tag"] == tag, "tag or immutable flag")
    require(release["repo"] == REPO and release["attestation_repo"] == REPO, "receipt repo")
    require(asset_sha(raw) == release["asset_sha256"], "fixture attestation mismatch")
    receipt = json.loads(raw)
    require(receipt["repo"] == REPO and receipt["tag"] == tag, "receipt identity")
    require(receipt["commit"] == compose_commit == release["commit"], "moved ref or commit")
    require(set(images) == COMPONENTS and set(receipt["observed"]) == COMPONENTS, "incomplete observation")
    require(all(re.fullmatch(r"docker.io/library/nginx@sha256:[a-f0-9]{64}", value)
                for value in images.values()), "invalid fixture image")
    require(receipt["observed"] == images, "observed digests differ from Compose")
    if observation is not None:
        require(observation == images, "running images differ from accepted receipt")
    return receipt


def acquire(lock):
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)


def self_test():
    tag, sha = "fixture-a", "a" * 40
    images = {key: "docker.io/library/nginx@sha256:" + char * 64
              for key, char in (("base", "a"), ("visual", "b"))}
    receipt = dict(repo=REPO, tag=tag, commit=sha, observed=images)
    packet = dict(repo=REPO, attestation_repo=REPO, tag=tag, immutable=True, commit=sha)
    failures = [
        ("tag mismatch", "fixture-b", receipt, packet, sha, images),
        ("wrong repo", tag, receipt | {"repo": "other/repo"}, packet, sha, images),
        ("one digest", tag, receipt | {"observed": {"base": images["base"]}}, packet, sha, images),
        ("moved commit", tag, receipt, packet, "c" * 40, images),
        ("right commit wrong running image", tag, receipt, packet, sha, images | {"visual": images["base"]}),
    ]
    for name, requested, body, release, revision, observed in failures:
        raw = json.dumps(body).encode()
        try:
            accept(requested, release | {"asset_sha256": asset_sha(raw)}, raw, revision, images, observed)
        except ValueError:
            print("Rejected synthetic", name)
        else:
            raise AssertionError(name)
    import tempfile
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "lock"
        with path.open("w") as first, path.open("r") as contender:
            acquire(first)
            try:
                acquire(contender)
            except BlockingIOError:
                print("Rejected concurrent synthetic deployment request")
            else:
                raise AssertionError("concurrent request admitted")


if __name__ == "__main__":
    if sys.argv[1:] == ["self-test"]:
        self_test()
    else:
        mode, tag, revision, expected_file = sys.argv[1:]
        images = json.loads(Path(expected_file).read_bytes())
        path = Path(f"{tag}.accepted.json")
        catalog = Path(f"{tag}.release-mock.json")
        if mode == "record":
            observed = json.loads(Path("runtime-observed.json").read_bytes())
            receipt = dict(repo=REPO, tag=tag, commit=revision, observed=observed)
            raw = json.dumps(receipt, sort_keys=True).encode()
            release = dict(repo=REPO, attestation_repo=REPO, tag=tag, immutable=True,
                           commit=revision, asset_sha256=asset_sha(raw))
            accept(tag, release, raw, revision, images, observed)
            with path.open("xb") as asset:
                asset.write(raw)
            with catalog.open("x") as fixture:
                json.dump(release, fixture)
            path.chmod(0o400)
            catalog.chmod(0o400)
            print(f"Recorded synthetic accepted receipt {tag} at {revision}")
        else:
            observation = json.loads(Path("runtime-observed.json").read_bytes()) if mode == "verify-replay" else None
            accept(tag, json.loads(catalog.read_bytes()), path.read_bytes(), revision, images, observation)
            print(f"Validated mock immutable release receipt: {mode} {tag} at {revision}")

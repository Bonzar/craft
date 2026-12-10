import hashlib
import os
import json
import pathlib
import re
import sys
import tarfile

payload_prefix = ("opt/craft/base/", "opt/craft/visual/", "usr/local/lib/craft-manager/",
                  "usr/local/share/craft-manager/bootstrap/")
manager_tag = re.compile(r"craft-platform-manager:craft-platform-manager-v[0-9]+\.[0-9]+\.[0-9]+")
manager_source = pathlib.Path(__file__).resolve().parent / "coolify/bootstrap/manager"
gate_sources = {
    **{f"usr/local/lib/craft-manager/native-gate/{name}": manager_source / "native-gate" / name
       for name in ("gateway.py", "supervisor.py")},
    "usr/local/lib/craft-manager/native-gate/layout.py": manager_source / "native-gate-layout.py",
    "usr/local/share/craft-manager/bootstrap/manager/native-gate-layout.py": manager_source / "native-gate-layout.py",
    **{f"usr/local/share/craft-manager/bootstrap/manager/{name}": manager_source / name
       for name in ("vpc-return-policy.py", "verify-vpc-rollout.py")},
}
removed_host_launchers = {"manager-test-gate-capsule.py", "plan-test-gate-capsule.py", "test-gate-systemd-host.py"}
pattern = re.compile(rb"-----BEGIN (?:RSA |EC |DSA |OPENSSH |ENCRYPTED )?PRIVATE KEY-----\s+[A-Za-z0-9+/]{24}|\b(?:gh[pousr]_[a-zA-Z0-9]{30,}|github_pat_[A-Za-z0-9_]{35,}|AKIA[A-Z0-9]{16}|sk-(?:proj-)?[a-zA-Z0-9_-]{35,})\b")
for file in sys.argv[1:]:
    print(pathlib.Path(file).name)
    with tarfile.open(file) as image:
        entries = json.load(image.extractfile("manifest.json"))
        assert len(entries) == 1
        manifest = entries[0]
        config = json.load(image.extractfile(manifest["Config"]))
        print("layers", len(manifest["Layers"]), "history_records", len(config["history"]),
              "uid", config["config"].get("User"), "revision", config["config"]["Labels"]["org.opencontainers.image.revision"])
        assert not pattern.search(json.dumps(config).encode())
        count = 0
        hits = []
        manager = any(manager_tag.fullmatch(tag) for tag in (manifest.get("RepoTags") or ()))
        expected_gate = {name: hashlib.sha256(source.read_bytes()).hexdigest()
                         for name, source in gate_sources.items()} if manager else {}
        gate_files = dict.fromkeys(expected_gate, 0)
        for layer in manifest["Layers"]:
            with tarfile.open(fileobj=image.extractfile(layer), mode="r|*") as payload:
                for item in payload:
                    name = item.name.removeprefix("./")
                    parts = pathlib.PurePosixPath(name).parts
                    if any(part in {".git", ".env", "auth.json", ".npmrc", ".netrc", "id_rsa", "id_ed25519"} for part in parts):
                        hits.append(("path", name))
                    if (manager and name.startswith("usr/local/share/craft-manager/bootstrap/")
                            and parts and parts[-1] in removed_host_launchers):
                        hits.append(("retired separate gateway launcher", name))
                    if name in expected_gate:
                        gate_files[name] += 1
                        if not item.isfile():
                            hits.append(("packaged gateway is not a regular file", name))
                    if item.isfile():
                        count += 1
                        f = payload.extractfile(item)
                        data = f.read()
                        if name in expected_gate and hashlib.sha256(data).hexdigest() != expected_gate[name]:
                            hits.append(("packaged gateway does not match pinned source", name))
                        reference_library = (
                            name == "usr/lib/x86_64-linux-gnu/libgnutls.so.30.34.3"
                            and hashlib.sha256(data).hexdigest() == os.environ["AUDIT_GNUTLS_HASH"]
                        )
                        if reference_library and pattern.search(data):
                            print("Excluded signature match in byte-identical upstream GnuTLS library")
                        # Official linux/amd64 docker:28.5.2-dind (pinned in the manager Dockerfile).
                        # This exact upstream binary triggers the token pattern.
                        reference_dockerd = (
                            name == "usr/local/bin/dockerd"
                            and hashlib.sha256(data).hexdigest()
                            == "f5662c71aa5fb15316a212c6888e0379661685f86e8a52aaadc116442e57b509"
                        )
                        if reference_dockerd and pattern.search(data):
                            print("Excluded signature match in byte-identical upstream dockerd")
                        if data.startswith(b"SQLite format 3\x00") or (
                            pattern.search(data) and not (reference_library or reference_dockerd)
                        ):
                            hits.append(("content", name))
                        if name.startswith(payload_prefix) and (re.search(r"\.(?:sqlite\d*|db|pem|key|env)(?:$|[.-])", name) or re.search(r"(?:test|prod)[-_](?:config|runtime)\.", name, re.I)):
                            hits.append(("packaged runtime config path", name))
        for name, occurrences in gate_files.items():
            if occurrences != 1:
                hits.append(("missing or duplicate packaged gateway", name))
        print("regular_entries", count, "findings", len(hits))
        for reason, name in sorted(set(hits)):
            print(reason, name)
        if hits:
            sys.exit(2)

import hashlib
import os
import json
import pathlib
import re
import sys
import tarfile

payload_prefix = ("opt/craft/base/", "opt/craft/visual/", "usr/local/lib/craft-manager/")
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
        for layer in manifest["Layers"]:
            with tarfile.open(fileobj=image.extractfile(layer), mode="r|*") as payload:
                for item in payload:
                    name = item.name.removeprefix("./")
                    parts = pathlib.PurePosixPath(name).parts
                    if any(part in {".git", ".env", "auth.json", ".npmrc", ".netrc", "id_rsa", "id_ed25519"} for part in parts):
                        hits.append(("path", name))
                    if item.isfile():
                        count += 1
                        f = payload.extractfile(item)
                        data = f.read()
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
        print("regular_entries", count, "findings", len(hits))
        for reason, name in sorted(set(hits)):
            print(reason, name)
        if hits:
            sys.exit(2)

"""Build and verify the full Personal Skills transport without logging skill text."""

import argparse
from collections import defaultdict
import hashlib
from html.parser import HTMLParser
from io import BytesIO
import json
import os
import posixpath
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import tomllib
from urllib.parse import unquote, urlsplit
import zipfile


# Only the Codex/Cloud catalogue is managed here. An unfamiliar skill must
# appear in the approved reference before it can enter an import set.
EXCLUDED = {"craft-snapshot-claude", "local-dev-browser-claude", "probe"}

RULES = {"behavior", "code"}
STANDALONE = {"agent-system", "personal-errand"}
RAW_PACKAGES = STANDALONE | {"craft-sync", "vm-changes", "personal-skills-refresh"}
APPROVED_ASSETS = {
    "modules/craft-task/skill/follow-up.mjs",
    "modules/vm-changes/skill/admission.mjs",
    "modules/mattpocock-grilling/skill/LICENSE.mattpocock-skills",
}


class Refused(ValueError):
    pass


def digest(data):
    return hashlib.sha256(data).hexdigest()


def fingerprint(records):
    lines = (records[key] + "  " + key + "\n" for key in sorted(records))
    return digest("".join(lines).encode("utf-8"))


def git(root, *args):
    proc = subprocess.run(["git", "--no-replace-objects", "-C", str(root), *args],
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False)
    if proc.returncode:
        raise Refused("cannot confirm the source checkout and commit history")
    return proc.stdout


def confirm(root, commit, base):
    for revision in (commit, base):
        if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", revision):
            raise Refused("expected full commit IDs")
    if (git(root, "rev-parse", "--show-prefix").strip()
            or git(root, "rev-parse", "HEAD").strip().decode() != commit):
        raise Refused("expected the approved commit at the repository root")
    git(root, "merge-base", "--is-ancestor", base, commit)
    if git(root, "status", "--porcelain", "--untracked-files=all", "--", "modules"):
        raise Refused("local changes under modules")
    return git(root, "rev-parse", commit + "^{tree}").strip().decode()


def safe_path(name):
    parts = name.split("/")
    if (len(parts) < 2 or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", parts[0])
            or any(not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", p)
                   or p.endswith(".") for p in parts[1:])):
        raise Refused("unexpected file name in managed material")


def read_files(directory):
    if directory.is_symlink() or not directory.is_dir():
        raise Refused("expected an approved mirror directory")
    files, names = {}, set()
    for path in directory.rglob("*"):
        if path.is_symlink():
            raise Refused("unexpected link in the reference")
        if path.is_dir():
            continue
        name = path.relative_to(directory).as_posix()
        safe_path(name)
        if not path.is_file() or name.casefold() in names:
            raise Refused("ambiguous reference entry")
        names.add(name.casefold())
        files[name] = path.read_bytes()
    return files


def inventory(repo, rev):
    entries, local = {}, defaultdict(dict)
    for raw in git(repo, "ls-tree", "-r", "-z", rev, "--", "modules").split(b"\0"):
        if not raw:
            continue
        meta, name = raw.split(b"\t", 1)
        mode, kind, oid = meta.decode().split()
        path = name.decode()
        parts = path.split("/", 2)
        if len(parts) != 3:
            continue
        _, slug, part = parts
        if slug in EXCLUDED or not (part.startswith(("skill/", "rules/")) or part == "module.toml"):
            continue
        if kind != "blob" or mode not in {"100644", "100755"}:
            raise Refused("unexpected source entry in " + slug)
        entries[path] = oid
        if part.startswith("skill/") and part != "skill/files":
            resource = part.removeprefix("skill/")
            safe_path(slug + "/" + resource)
            if not (resource.endswith(".md") or path in APPROVED_ASSETS):
                raise Refused("unreviewed resource " + slug + "/" + resource)
            local[slug][resource] = path

    def read(path):
        if path not in entries:
            raise Refused("unknown module or missing source: " + path)
        return git(repo, "cat-file", "blob", entries[path]).decode()

    depends = {}
    for slug in sorted(set(local) | RULES.intersection(p.split("/")[1] for p in entries)):
        folder = "modules/" + slug + "/"
        config = tomllib.loads(read(folder + "module.toml"))
        requirements = config.get("requires", [])
        if (config.get("slug") != slug or not isinstance(requirements, list)
                or not all(isinstance(s, str) and re.fullmatch(r"[a-z0-9][a-z0-9-]*", s)
                           for s in requirements)):
            raise Refused("invalid module definition: " + slug)
        depends[slug] = sorted(requirements)
        if slug in RULES:
            continue
        if "SKILL.md" not in local[slug]:
            raise Refused("missing entry point: " + slug)
        if folder + "skill/files" in entries:
            for line in read(folder + "skill/files").splitlines():
                item = line.strip()
                if not item:
                    continue
                name = item.split("/")[-1]
                path = folder + item
                if not item.startswith("rules/") or not item.endswith(".md") or path not in entries:
                    raise Refused("unknown declared file: " + slug)
                if name in local[slug]:
                    raise Refused("attachment collision in " + slug)
                local[slug][name] = path
    return entries, local, depends


def origins(inventory_data):
    entries, local, requires = inventory_data
    mapping = {}
    for root in sorted(local):
        visited, pending = set(), set()

        def add(name, path):
            key = root + "/" + name
            safe_path(key)
            if key in mapping:
                raise Refused("attachment collision: " + key)
            if path not in entries:
                raise Refused("missing attachment: " + key)
            mapping[key] = path

        def visit(slug):
            if slug in visited:
                return
            if slug in pending:
                raise Refused("dependency cycle in " + root)
            if slug not in requires:
                raise Refused("unknown dependency in " + root)
            pending.add(slug)
            if slug in RULES:
                add(slug + ".md", "modules/" + slug + "/rules/" + slug + ".md")
            else:
                for name, path in sorted(local[slug].items()):
                    if name == "SKILL.md" and root != slug:
                        name = slug + ".md"
                    add(name, path)
                if root == slug and slug in {"craft-snapshot", "turn-review"}:
                    add("procedure.md", local[slug]["SKILL.md"])
            if root not in STANDALONE:
                for dependency in requires[slug]:
                    if dependency != "craft-sync":
                        visit(dependency)
            pending.remove(slug)
            visited.add(slug)

        visit(root)
    return mapping


def recover_reference(repo, base_inventory, snapshot):
    """Recreate the reference inputs of an already approved Cloud export.

    This is not an importer. The caller checks the independently supplied
    fingerprint for *all* files before using even one byte as a baseline.
    """
    entries = base_inventory[0]
    layout = origins(base_inventory)
    if set(snapshot) != {k for k in layout if k.endswith(".md")}:
        raise Refused("expected a complete Markdown snapshot")
    result = dict(snapshot)
    for name, path in layout.items():
        slug = name.split("/", 1)[0]
        if path in APPROVED_ASSETS or slug in RAW_PACKAGES:
            result[name] = git(repo, "cat-file", "blob", entries[path])

    # In the mixed Cloud catalogue, the task entry point and one dependency
    # can lag behind the reviewed copy. Preserve the Cloud-specific preamble.
    attachment = "craft-project-review/craft-task.md"
    if attachment in layout:
        original = result[attachment]
        entry = result["craft-task/SKILL.md"]
        prefix, boundary, _ = entry.partition(b"\n\n# ")
        title, marker, body = original.partition(b"\n\n# ")
        if (not boundary or not marker or b"\n## Cloud\n" not in prefix
                or prefix.split(b"\n---", 1)[0] != title.split(b"\n---", 1)[0]):
            raise Refused("unexpected Cloud task header")
        for name, path in layout.items():
            if path == layout[attachment]:
                result[name] = prefix + marker + body if name == "craft-task/SKILL.md" else original
    return result


class HtmlTargets(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        for key, value in attrs:
            if key in ("href", "src") and value:
                self.links.append(value)


def targets(markdown):
    """Resolve CommonMark definitions, including shortcut and image references."""
    try:
        proc = subprocess.run(["pandoc", "--sandbox", "--from=commonmark", "--to=json"],
                              input=markdown, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              timeout=15, check=True)
        parsed = json.loads(proc.stdout)
        pending = [parsed["blocks"]]
    except (OSError, subprocess.SubprocessError, KeyError, ValueError, TypeError):
        raise Refused("cannot parse Markdown with Pandoc in sandbox mode") from None
    links = []
    while pending:
        part = pending.pop()
        if isinstance(part, list):
            pending.extend(part)
        elif isinstance(part, dict):
            kind, data = part.get("t"), part.get("c")
            if kind in ("Link", "Image"):
                links.append(data[-1][0])
            elif kind in ("RawInline", "RawBlock") and data[0] == "html":
                html = HtmlTargets()
                html.feed(data[1])
                html.close()
                links.extend(html.links)
            pending.extend(part.values())
    return links


def check_target(name, link, inventory_paths):
    slug, item = name.split("/", 1)
    if re.match(r"(?i)^(https?|block|date)://", link):
        return
    location = urlsplit(link)
    if location.scheme or location.netloc:
        raise Refused("unreviewed link scheme in " + name)
    if not location.path:
        return
    path = unquote(location.path, errors="strict")
    target = posixpath.normpath(posixpath.join(posixpath.dirname(item), path))
    # Check relative to the root of the individual archive. Even a path
    # returning to an identically named directory cannot leave that root.
    if (target.startswith(("/", "../")) or target == ".." or "\\" in path
            or slug + "/" + target not in inventory_paths):
        raise Refused("broken package link in " + name)


def compile_files(repo, old, new, reference):
    before, after = origins(old), origins(new)
    if set(reference) != before.keys():
        raise Refused("reference and module inventory differ")
    if before != after or old[2] != new[2]:
        raise Refused("module membership, dependencies or file mapping changed")
    blobs, links = {}, {}

    def fetch(oid):
        if oid not in blobs:
            blobs[oid] = git(repo, "cat-file", "blob", oid)
        return blobs[oid]

    result = {}
    for name, path in sorted(before.items()):
        prior, current = fetch(old[0][path]), fetch(new[0][path])
        # Some Cloud files have extra instructions, redacted links or a
        # different entry point. Never replace those with raw checkout text.
        if path in APPROVED_ASSETS and not prior == current == reference[name]:
            raise Refused("changed script or license requires review: " + name)
        if name.split("/", 1)[0] in RAW_PACKAGES and prior != reference[name]:
            raise Refused("reference differs from its source: " + name)
        if prior == reference[name]:
            result[name] = current
        elif prior == current:
            result[name] = reference[name]
        else:
            raise Refused("changed Cloud-specific source requires review: " + name)
        if not name.endswith(".md"):
            continue
        text = result[name].decode()
        if re.search(r"\{\{[A-Z][A-Z0-9_]*\}\}", text):
            raise Refused("unresolved template parameter in " + name)
        if re.search(r"(?i)\b[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}\b", text):
            raise Refused("specific identifier requires review in " + name)
        slug = name.split("/", 1)[0]
        if result[name] not in links:
            links[result[name]] = targets(result[name])
        for link in links[result[name]]:
            check_target(name, link, after)
        if name.endswith("/SKILL.md"):
            header = text.split("\n---", 1)
            if (len(header) != 2 or not header[0].startswith("---\n")
                    or re.findall(r"(?m)^name: *([^\n]+)$", header[0]) != [slug]):
                raise Refused("incorrect entry point " + name)
    return result


def archive(files):
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as output:
        for name, data in sorted(files.items()):
            meta = zipfile.ZipInfo(name)
            meta.create_system = 3
            meta.external_attr = (stat.S_IFREG | 0o600) << 16
            output.writestr(meta, data)
    return buf.getvalue()


def assemble(files, source, baseline, previous):
    groups = defaultdict(dict)
    transport, checks = {}, {}
    for key, data in sorted(files.items()):
        slug, name = key.split("/", 1)
        groups[slug][name] = data
        transport["mirror/" + key] = data
        checks[key] = digest(data)
    changes = {key: {"from": previous[key], "to": value} for key, value in checks.items()
               if previous[key] != value}
    manifest = {"format": 1, "source": source, "reference": baseline, "changes": changes,
                "files": checks, "sha256": fingerprint(checks), "packages": {}}
    for slug, entries in groups.items():
        payload = archive(entries)
        transport["import/" + slug + ".zip"] = payload
        manifest["packages"][slug] = digest(payload)
    transport["manifest.json"] = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
    return archive(transport), manifest


def verify_members(container, expected):
    with zipfile.ZipFile(container) as bundle:
        if sorted(bundle.namelist()) != sorted(expected):
            raise Refused("unexpected, duplicate or missing archive entry")
        for info in bundle.infolist():
            if (not stat.S_ISREG(info.external_attr >> 16)
                    or info.file_size != len(expected[info.filename])
                    or bundle.read(info) != expected[info.filename]):
                raise Refused("archive entry changed")


def check_transport(path, payload, files):
    # Compare to a fresh build, not to a manifest from the archive under test.
    if (path.is_symlink() or not path.is_file() or path.stat().st_size != len(payload)
            or path.read_bytes() != payload):
        raise Refused("transport differs from the reviewed build")
    with zipfile.ZipFile(path) as outer:
        for key, data in files.items():
            if outer.read("mirror/" + key) != data:
                raise Refused("mirror mismatch")
        for slug in {k.split("/", 1)[0] for k in files}:
            contents = {k.split("/", 1)[1]: v for k, v in files.items() if k.startswith(slug + "/")}
            verify_members(BytesIO(outer.read("import/" + slug + ".zip")), contents)


def audit(directory, expected):
    """Check observed files as-is, never use recovered bytes as installation evidence."""
    observed = {k: digest(v) for k, v in read_files(directory).items()}
    shared = expected.keys() & observed.keys()
    different = {k: {"observed": observed[k], "expected": expected[k]} for k in shared
                 if observed[k] != expected[k]}
    return {"matched": len(shared) - len(different), "different": different,
            "missing": sorted(expected.keys() - observed.keys()),
            "extra": sorted(observed.keys() - expected.keys())}


def run(args):
    if args.audit and not args.verify:
        raise Refused("use --audit with --verify")
    repo = args.checkout.resolve(strict=True)
    ref = args.reference or args.catalog
    output = args.output
    for private in (repo, ref.resolve(strict=True)):
        if output.resolve().is_relative_to(private):
            raise Refused("keep the transport separate from source and reference")
    if ref.resolve().is_relative_to(repo):
        raise Refused("keep the private reference outside the checkout")
    tree = confirm(repo, args.commit, args.base)
    old, new = inventory(repo, args.base), inventory(repo, args.commit)
    reference = read_files(ref)
    if args.catalog:
        reference = recover_reference(repo, old, reference)
    previous = {k: digest(v) for k, v in reference.items()}
    if not previous or fingerprint(previous) != args.reference_sha256:
        raise Refused("reference differs from the approved fingerprint")
    files = compile_files(repo, old, new, reference)
    source = {"commit": args.commit, "tree": tree}
    baseline = {"commit": args.base, "sha256": args.reference_sha256}
    payload, manifest = assemble(files, source, baseline, previous)
    if args.verify:
        check_transport(output, payload, files)
    else:
        with tempfile.NamedTemporaryFile(dir=output.parent) as tmp:
            tmp.write(payload)
            tmp.flush()
            check_transport(Path(tmp.name), payload, files)
            confirm(repo, args.commit, args.base)
            os.link(tmp.name, output)
    report = {"source": source, "reference": baseline, "packages": len(manifest["packages"]),
              "files": len(files), "sha256": manifest["sha256"], "transportSha256": digest(payload)}
    if args.audit:
        report["audit"] = audit(args.audit, manifest["files"])
    print(json.dumps(report, sort_keys=True))
    if args.audit and (report["audit"]["matched"] != len(files) or report["audit"]["extra"]):
        return 3
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkout", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--commit", required=True, help="approved HEAD")
    parser.add_argument("--base", required=True, help="source commit of the approved reference")
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--reference", type=Path, help="private mirror directory")
    inputs.add_argument("--catalog", type=Path, help="complete Cloud Markdown snapshot")
    parser.add_argument("--reference-sha256", required=True, help="approved file-set fingerprint")
    parser.add_argument("--verify", action="store_true", help="check the existing ZIP without writing")
    parser.add_argument("--audit", type=Path, help="compare visible files as-is after verification")
    try:
        return run(parser.parse_args())
    except Refused as exc:
        print("refresh: " + str(exc), file=sys.stderr)
        return 2
    except (ValueError, OSError, zipfile.BadZipFile):
        print("refresh: check input paths, permissions and output name", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

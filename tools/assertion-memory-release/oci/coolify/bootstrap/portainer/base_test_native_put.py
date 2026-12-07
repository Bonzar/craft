"""Inactive Base TEST scoped native Portainer PUT contract."""
import json,re,hashlib
IMAGE=r'ghcr\.io/bonzar/assertion-memory@sha256:[a-f0-9]{64}'
HEX=r"[a-f0-9]{40}"
MARK='__BASE_TEST_IMAGE_DIGEST__'
def unique(pairs):
 d=dict(pairs)
 if len(d)!=len(pairs): raise ValueError('duplicate')
 return d
def apply(cmd,raw,c,verify,read,healthy,reserve,put):
 if cmd!='configured-base-test-deploy' or not 0<len(raw)<=768: raise ValueError('command_or_size')
 d=json.loads(raw,object_pairs_hook=unique)
 if (type(d) is not dict or set(d)!={'service','environment','tag','source','release_id','image'}
     or (d['service'],d['environment'])!=('base','test') or type(d['release_id']) is not int or d['release_id']<=0):
  raise ValueError('target')
 for k,p in [('tag',r'assertion-memory-v[0-9]+\.[0-9]+\.[0-9]+'),('source','[a-f0-9]{40}'),('image',IMAGE)]:
  if type(d[k]) is not str or not re.fullmatch(p,d[k]): raise ValueError('descriptor')
 if verify(d)!=(d,c['caller']): raise ValueError('proof')
 t=c['template']
 if hashlib.sha256(t.encode()).hexdigest()!=c['hash'] or t.count(MARK)!=1 or re.findall(r'(?m)^\s*image:\s*(.*?)\s*$',t)!=['"'+MARK+'"']:
  raise ValueError('template')
 sid,eid=c['stack'],c['endpoint']
 if read(sid)!=(sid,eid,c['stack_name'],'standalone-string',c['env']): raise ValueError('stack')
 if healthy(d['image']):return 'already_healthy'
 if not reserve(sid,d): raise ValueError('unresolved_or_duplicate')
 put(f'/api/stacks/{sid}?endpointId={eid}',dict(StackFileContent=t.replace(MARK,d['image']),Env=c['env'],Prune=False,PullImage=True))
 return 'awaiting_independent_readback'

from pathlib import Path
import os
import fcntl
from contextlib import contextmanager
import subprocess
from urllib.parse import quote, urlencode


def verify_artifact(descriptor, *, gh_path, gh_sha256, signer_sha, image_bundle,
                    receipt, receipt_bundle, release, run=subprocess.run):
    """Verify the image and its signed release mapping independently."""
    if (not re.fullmatch(HEX, signer_sha)
            or hashlib.sha256(Path(gh_path).read_bytes()).hexdigest() != gh_sha256):
        raise ValueError("untrusted_verifier")
    if release != (descriptor["release_id"], descriptor["tag"], descriptor["source"]):
        raise ValueError("release_identity_mismatch")
    for subject, bundle, workflow in (
        ("oci://" + descriptor["image"], image_bundle, "prepare-craft-release-image.yml"),
        (str(receipt), receipt_bundle, "release-please.yml"),
    ):
        run([str(gh_path), "attestation", "verify", subject,
             "--repo", "Bonzar/craft",
             "--signer-workflow", f"Bonzar/craft/.github/workflows/{workflow}",
             "--signer-digest", signer_sha, "--source-digest", signer_sha,
             "--source-ref", "refs/heads/main", "--predicate-type", "https://slsa.dev/provenance/v1",
             "--deny-self-hosted-runners", "--bundle", str(bundle)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, timeout=30, check=True)
    proof = json.loads(Path(receipt).read_text())
    if any(proof.get(key) != expected for key, expected in {
        "product": "base",
        "release_tag": descriptor["tag"],
        "source_sha": descriptor["source"],
        "image": descriptor["image"],
        "anonymous_pull": "PASS",
    }.items()):
        raise ValueError("signed_release_mapping_mismatch")


@contextmanager
def journal_lock(directory, stack):
    fd = os.open(Path(directory) / f"stack-{int(stack)}.lock",
                 os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def sync_directory(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def completed_receipt(directory, stack, descriptor):
    return Path(directory) / f"stack-{int(stack)}-release-{int(descriptor['release_id'])}.done"


def reserve_pending(directory, stack, descriptor):
    path = Path(directory) / f"stack-{int(stack)}.pending"
    with journal_lock(directory, stack):
        if os.path.lexists(completed_receipt(directory, stack, descriptor)):
            return False
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        except FileExistsError:
            return False
        with os.fdopen(fd, "w") as receipt:
            json.dump(descriptor, receipt, sort_keys=True)
            receipt.flush()
            os.fsync(receipt.fileno())
        sync_directory(directory)
        return True


def reconcile_pending(directory, stack, descriptor, verify_applied):
    """Require verified operation acceptance and exact healthy runtime readback."""
    pending = Path(directory) / f"stack-{int(stack)}.pending"
    stopped = completed_receipt(directory, stack, descriptor)
    with journal_lock(directory, stack):
        try:
            fd = os.open(pending, os.O_RDONLY | os.O_NOFOLLOW)
        except FileNotFoundError:
            return False
        with os.fdopen(fd) as receipt:
            if json.load(receipt) != descriptor or verify_applied(stack, descriptor) is not True:
                return False
        try:
            os.link(pending, stopped, follow_symlinks=False)
        except FileExistsError:
            if not os.path.samestat(pending.stat(), stopped.lstat()):
                return False
        sync_directory(directory)
        pending.unlink()
        sync_directory(directory)
        return True


def observe_native(get, endpoint, expected, *, stack):
    base=f"/api/endpoints/{int(endpoint)}/docker"
    labels=[f"com.docker.compose.project={stack}","com.docker.compose.service=base"]
    query=urlencode({"filters":json.dumps({"label":labels})})
    rows=get(f"{base}/containers/json?{query}")
    if len(rows)!=1 or not re.fullmatch(r"[a-f0-9]{64}",rows[0]["Id"]):
        return False
    container=get(f"{base}/containers/{rows[0]['Id']}/json")
    configured=container["Config"]
    if (not all(configured.get("Labels",{}).get(k)==v for k,v in
                (("com.docker.compose.project",stack),("com.docker.compose.service","base")))
            or configured.get("Image")!=expected
            or container["State"].get("Running") is not True
            or container["State"].get("Health",{}).get("Status")!="healthy"
            or not re.fullmatch(r"sha256:[a-f0-9]{64}",container["Image"])):
        return False
    image=get(f"{base}/images/{quote(container['Image'],safe=':')}/json")
    return image.get("Id")==container["Image"] and expected in (image.get("RepoDigests") or [])


"""Validate the one-file TEST bundle and register inert GitHub TEST candidates."""
import base64
import ipaddress
import json
from pathlib import Path
import re
import sys

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519
from github_app import REPO, TEST, app_jwt, github, private_file, seal


def fields(value, expected, scope):
    if type(value) is not dict or set(value) != expected:
        raise ValueError(f"{scope}: unexpected or missing fields")


def value(value, pattern, label):
    if type(value) is not str or not re.fullmatch(pattern, value):
        raise ValueError(f"{label}: invalid format")


def unique(pairs):
    result=dict(pairs)
    if len(result)!=len(pairs):
        raise ValueError("bundle has duplicate fields")
    return result


def prepare(config):
    fields(config, {"github_app","environments"}, "TEST bundle")
    app=config["github_app"]
    fields(app, {"client_id","installation_id","private_key_pem"}, "GitHub App")
    value(app["client_id"], r"[A-Za-z0-9_]{4,64}", "GitHub App client ID")
    value(app["installation_id"], r"[1-9][0-9]{0,19}", "installation ID")
    if not isinstance(app["private_key_pem"], str):
        raise ValueError("App key must be PEM")
    scopes=config["environments"]
    fields(scopes, set(TEST), "TEST Environments")
    candidates={}
    for scope,item in scopes.items():
        fields(item, {"vm_id","ssh_host","ssh_port","ssh_host_pin","ssh_key"}, scope)
        value(item["vm_id"], r"[a-z0-9][a-z0-9-]{2,63}", f"{scope} VM")
        try:
            address=ipaddress.IPv4Address(item["ssh_host"])
        except (TypeError,ValueError):
            raise ValueError(f"{scope}: expected public IPv4 receiver") from None
        if not address.is_global or address.is_multicast or address.is_reserved:
            raise ValueError(f"{scope}: expected public IPv4 receiver")
        value(item["ssh_port"], r"[1-9][0-9]{0,4}", f"{scope} port")
        if not 1024<=int(item["ssh_port"])<=65535:
            raise ValueError(f"{scope}: expected dedicated non-admin port")
        exact_host=f"[{address}]:{item['ssh_port']} "
        pin=item["ssh_host_pin"]
        if not isinstance(pin,str):
            raise ValueError(f"{scope}: invalid host pin")
        pin=pin.removeprefix(exact_host)
        value(pin,r"ssh-ed25519 [A-Za-z0-9+/=]{60,120}",f"{scope} pin")
        try:
            key=serialization.load_ssh_private_key(item["ssh_key"].encode("ascii"),password=None)
        except (AttributeError, ValueError, TypeError):
            raise ValueError(f"{scope}: invalid unencrypted deploy key") from None
        if not isinstance(key,ed25519.Ed25519PrivateKey):
            raise ValueError(f"{scope}: expected Ed25519 deploy key")
        public=key.public_key().public_bytes(serialization.Encoding.OpenSSH,serialization.PublicFormat.OpenSSH)
        candidates[scope]=(item,pin,public)
    if len({x[2] for x in candidates.values()})!=len(TEST):
        raise ValueError("TEST deploy identities must be distinct")
    return app,candidates


def stage(app, candidates, request=github, *, mode="candidate"):
    if mode not in ("candidate", "register-test-target") or set(candidates) != set(TEST):
        raise ValueError("unexpected TEST registration mode or scope")
    active = mode == "register-test-target"
    prefix = "RELEASE_" if active else "RELEASE_DIRECT_TEST_"
    root=f"/repos/{REPO}"
    grant=request("POST",f"/app/installations/{app['installation_id']}/access_tokens",app_jwt(app),
                  {"repositories":["craft"],"permissions":{"environments":"write"}})
    token=grant["token"]
    try:
        repos=request("GET","/installation/repositories",token)
        if set(r["full_name"] for r in repos["repositories"])!={REPO} or repos["total_count"]!=1:
            raise ValueError("unexpected installation repository scope")
        if grant.get("permissions",{}).get("environments")!="write":
            raise ValueError("installation lacks Environments write")
        resolved={}
        for scope,(item,pin,_) in candidates.items():
            env=f"{root}/environments/{scope}"
            public=request("GET",f"{env}/secrets/public-key",token)
            variables={f"{prefix}{label}":item[field]
                       for label,field in (("VM_ID","vm_id"),("SSH_HOST","ssh_host"),("SSH_PORT","ssh_port"))}
            secrets={
                f"{prefix}SSH_HOST_PIN":pin,
                f"{prefix}SSH_KEY":item["ssh_key"],
            }
            resolved[env]=(public,variables,secrets)
        for env,(public,variables,secrets) in resolved.items():
            for name, secret in secrets.items():
                path = f"{env}/secrets/{name}"
                if active or request("GET", path, token, missing=True) is None:
                    request("PUT", path, token, {"key_id": public["key_id"],
                                                  "encrypted_value": seal(secret.encode(), public["key"])})
                request("GET", path, token)
            for name, wanted in variables.items():
                path = f"{env}/variables/{name}"
                prior = request("GET", path, token, missing=True)
                if prior is None:
                    request("POST", f"{env}/variables", token, {"name": name, "value": wanted})
                elif prior.get("value") != wanted:
                    request("PATCH", path, token, {"name": name, "value": wanted})
                if request("GET", path, token).get("value") != wanted:
                    raise ValueError("TEST variable read-back mismatch")
            print(f"{env.rsplit('/',1)[-1]}: {mode} variables verified, secret names present", flush=True)
    finally:
        request("DELETE","/installation/token",token)


if __name__=="__main__":
    try:
        raw=json.loads(private_file(Path("/run/input.json")),object_pairs_hook=unique)
        mode = raw.pop("registration_mode", "candidate")
        raw.pop("receiver_host_key")
        raw.pop("broker")
        app,candidates=prepare(raw)
        stage(app,candidates,mode=mode)
    except (KeyError,TypeError,OSError,UnicodeError,ValueError) as error:
        if type(error) is ValueError:
            print(str(error),file=sys.stderr)
        else:
            print("TEST bootstrap input/API error",file=sys.stderr)
        raise SystemExit(1)

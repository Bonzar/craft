"""Parse one root-owned specifically approved cold-bootstrap window (TEST only)."""
import hashlib
import re
from pathlib import Path

SHA = re.compile(r"[0-9a-f]{64}\Z")
REV = re.compile(r"[0-9a-f]{40}\Z")
TAG = re.compile(r"craft-platform-manager-v(?:0|[1-9][0-9]*)[.](?:0|[1-9][0-9]*)[.](?:0|[1-9][0-9]*)\Z")
TEST_UNIT = "craft-codex-base-test.service"
TEST_SOCKET = "craft-codex-base-test.socket"
REVISION_ROOT = Path("/opt/craft-codex-filter/test-revisions")
KEYS = {
    "schema","stage","mode","test_service","test_socket","candidate_source","candidate_tag","candidate_release_id",
    "old_service_sha256","old_socket_sha256","old_gate_sha256","new_service_sha256","new_gate_sha256","outside_sha256",
    "not_before_unix","expires_unix","allow_interrupt_test_only",
}


def admission(document, pins, *, wall_now, monotonic_now, grant_type):
    if (not isinstance(document,dict) or set(document)!=KEYS
        or tuple(document[k] for k in ("schema","stage","mode","test_service","test_socket"))
        !=("craft.test-native-gate-operator-grant/v1","test","cold_bootstrap",TEST_UNIT,TEST_SOCKET)
        or document["allow_interrupt_test_only"] is not True):
        raise ValueError("Exact TEST cold bootstrap authority required")
    bindings={"candidate_source":"source","candidate_tag":"tag","candidate_release_id":"release_id",
              "old_service_sha256":"service_sha256","old_socket_sha256":"socket_sha256","old_gate_sha256":"gate_sha256"}
    if any(document[k]!=pins[v] for k,v in bindings.items()):
        raise ValueError("Operator grant is not for this candidate and predecessor")
    for key in (*tuple(bindings)[3:],"new_service_sha256","new_gate_sha256","outside_sha256"):
        if not isinstance(document[key],str) or not SHA.fullmatch(document[key]):
            raise ValueError("Malformed activation witness")
    t0,t1=document["not_before_unix"],document["expires_unix"]
    if (not isinstance(document["candidate_source"],str) or not REV.fullmatch(document["candidate_source"])
        or not isinstance(document["candidate_tag"],str) or not TAG.fullmatch(document["candidate_tag"])
        or type(document["candidate_release_id"]) is not int or document["candidate_release_id"]<1
        or type(t0) is not int or type(t1) is not int or not (t0<=wall_now<t1-45 and 45<t1-t0<=300)):
        raise ValueError("Invalid or expired approved TEST rollout window")
    return grant_type(document["old_service_sha256"],document["new_service_sha256"],
                      document["old_socket_sha256"],document["outside_sha256"],
                      monotonic_now+t1-wall_now-45,"cold_bootstrap",document["old_gate_sha256"],document["new_gate_sha256"])


def candidate_unit(old_bytes, pins):
    """Change solely the executable script in the already independently approved TEST unit."""
    if hashlib.sha256(old_bytes).hexdigest()!=pins["service_sha256"]:
        raise ValueError("Current TEST service bytes do not match approved predecessor")
    installed=pins["old_revision"]; new=pins["source"]
    if (not isinstance(new,str) or not REV.fullmatch(new) or new==installed
        or (installed is not None and (not isinstance(installed,str) or not REV.fullmatch(installed)))):
        raise ValueError("Unknown TEST gateway generation")
    previous=Path("/opt/craft-codex-filter/gateway.py") if installed is None else REVISION_ROOT/installed/"gateway.py"
    next_path=REVISION_ROOT/new/"gateway.py"
    values=old_bytes.decode("ascii").splitlines(keepends=True)
    matches=[i for i,l in enumerate(values) if l.startswith("ExecStart=")]
    if len(matches)!=1:
        raise ValueError("Unexpected TEST ExecStart cardinality")
    i=matches[0]
    prefix=f"ExecStart=/opt/craft-codex-filter/venv/bin/python3 -I -B {previous} --socket-activation --listen {pins['front']} "
    if not values[i].startswith(prefix) or not re.fullmatch(r"[a-zA-Z0-9_./ -]+\n?",values[i].removeprefix(prefix)):
        raise ValueError("Unexpected active TEST launcher")
    values[i]=values[i].replace(str(previous),str(next_path),1)
    return "".join(values).encode("ascii")

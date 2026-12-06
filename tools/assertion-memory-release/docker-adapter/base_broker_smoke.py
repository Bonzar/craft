"""Exercise the original configured Base TEST OIDC gate, with a fixture issuer."""
import base64
from dataclasses import asdict
import json
import os
from pathlib import Path
import pwd
import sqlite3
import subprocess
import sys
import tempfile
from threading import Thread

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from broker import Broker
import base_payload
import configured_base_test_gate as gate
import release_core
from smoke import base_fixture, digest, fixture


def enc(raw):
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def enc_int(value):
    return enc(value.to_bytes((value.bit_length()+7)//8,"big"))


def run(root, image, qa, revision):
    hook=fixture(root/"test","base","test",image)
    peer=pwd.getpwnam("craft-operator")
    ep=root/"socket"
    ep.mkdir()
    os.chown(ep,0,peer.pw_gid)
    ep.chmod(0o750)
    socket_path=ep/"broker.sock"
    signer=rsa.generate_private_key(public_exponent=65537,key_size=2048)
    modulus=signer.public_key().public_numbers().n
    keys={"keys":[{"kid":"fixture","kty":"RSA","n":enc_int(modulus),"e":enc_int(65537)}]}
    policy=gate.Policy("69553180b5704350ed34ecdf1085789ecd96488a","EN_SYNTHETIC","fixture-vm",mode="pinned_wrapper")
    raw=base_fixture(qa,1)
    bad=base_fixture(qa,2)
    state=root/"nonce.sqlite3"
    previous=None

    def deploy(rev,sha,stream):
        def dispatch(action,release):
            if sha==digest(bad) and action=="smoke" and release.name!=previous:
                hook.stop()
                raise RuntimeError("fixture readiness denied")
            hook(action,release)
        return base_payload.deploy(stream,rev,sha,root=hook.root,config=hook.control,hook=dispatch)

    def receive(stream):
        with sqlite3.connect(state) as db:
            return gate.receive(stream,policy,gate.Ledger(db),deploy,keys=lambda:keys,clock=lambda:2000)

    def call(frame, body=b"", *, command="configured-base-test"):
        r=subprocess.run(["/usr/bin/setpriv",f"--reuid={peer.pw_uid}",f"--regid={peer.pw_gid}",
             "--clear-groups","--no-new-privs","/usr/bin/python3",str(Path(__file__).with_name("receiver_forward.py")),
             "base-test",str(socket_path)],input=json.dumps(frame).encode()+b"\n"+body,capture_output=True,
             timeout=55,env={"PATH":"/usr/bin:/bin","PYTHONPATH":os.environ["PYTHONPATH"],"SSH_ORIGINAL_COMMAND":command})
        return r.returncode,json.loads(r.stdout)

    def frame(run_id, body, *, sha=None, rev=revision, env=gate.ENV):
        i=gate.Intent(str(run_id),revision,"workflow_run","assertion-memory-v0.0.1","2","3","4",rev,sha or digest(body))
        request={"op":"challenge","intent":asdict(i)}
        rc,reply=call(request)
        assert rc==0 and reply["status"]=="ok"
        nonce=reply["nonce"]
        claims=dict(iss=gate.ISSUER,aud=gate.audience(policy,i,nonce),sub=f"repo:{gate.REPOSITORY}:environment:{gate.ENV}",
          environment=env,environment_node_id=policy.environment_node_id,repository=gate.REPOSITORY,
          repository_id=policy.repository_id,repository_owner="Bonzar",repository_owner_id=str(gate.OWNER_ID),
          workflow_ref=gate.WRAPPER,workflow_sha=revision,sha=revision,ref="refs/heads/main",ref_type="branch",
          run_attempt="1",run_id=i.run,event_name=i.trigger,runner_environment="github-hosted",
          job_workflow_ref=gate.REUSABLE+"@"+policy.reusable_sha,job_workflow_sha=policy.reusable_sha,
          iat=2000,nbf=1950,exp=2100)
        data=".".join(enc(json.dumps(x).encode()) for x in ({"alg":"RS256","kid":"fixture"},claims))
        token=data+"."+enc(signer.sign(data.encode(),padding.PKCS1v15(),hashes.SHA256()))
        return request|{"op":"deploy","nonce":nonce,"token":token}

    try:
        with Broker(socket_path,peer.pw_uid,peer.pw_gid,receive) as broker:
            t=Thread(target=broker.serve_forever,daemon=True)
            t.start()
            try:
                for result in (call({},command="id"),call(frame(10,raw,env="production"),raw),
                   call(frame(11,raw,sha="0"*64),raw),call(frame(12,raw,rev="0"*40),raw)):
                    assert result[0]==1 and result[1]["status"]=="rejected"
                assert hook.current() is None
                first=frame(13,raw)
                rc,receipt=call(first,raw)
                assert rc==0 and receipt=={"status":"ok","environment":"test","revision":revision,"sha256":digest(raw)}
                previous=Path(release_core.current_target(hook.root)).name
                identity=hook.current()["Id"]
                assert call(first,raw)[0]==1
                assert call(frame(14,raw),raw)==(0,receipt) and hook.current()["Id"]==identity
                assert call(frame(15,bad),bad)[0]==1
                assert Path(release_core.current_target(hook.root)).name==previous
                assert hook.current()["Config"]["Labels"]["assertion.adapter.release"]==previous
                assert not (hook.root/release_core.PENDING).exists()
                print("base test nonroot→broker→docker pinned_oidc_fixture=PASS receipt=PASS replay=PASS "
                      "repeat=PASS rollback=PASS bad_command_digest_revision_env=PASS",flush=True)
            finally:
                broker.shutdown()
                t.join()
    finally:
        hook.stop()


if __name__=="__main__":
    with tempfile.TemporaryDirectory(prefix="craft-base-broker-proof.",dir="/opt") as temp:
        root=Path(temp)
        root.chmod(0o755)
        run(root,sys.argv[1],Path(sys.argv[2]),sys.argv[3])

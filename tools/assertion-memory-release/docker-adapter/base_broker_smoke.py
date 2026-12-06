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
    state=root/"nonce.sqlite3"

    def deploy(rev,sha,stream):
        return base_payload.deploy(stream,rev,sha,root=hook.root,config=hook.control,hook=hook)

    def receive(stream):
        with sqlite3.connect(state) as db:
            return gate.receive(stream,policy,gate.Ledger(db),deploy,keys=lambda:keys,clock=lambda:2000)

    def call(frame, body=b"", *, command="configured-base-test"):
        r=subprocess.run(["/usr/bin/setpriv",f"--reuid={peer.pw_uid}",f"--regid={peer.pw_gid}",
             "--clear-groups","--no-new-privs","/usr/bin/python3",str(Path(__file__).with_name("receiver_forward.py")),
             "base-test",str(socket_path)],input=json.dumps(frame).encode()+b"\n"+body,capture_output=True,
             timeout=55,env={"PATH":"/usr/bin:/bin","PYTHONPATH":os.environ["PYTHONPATH"],"SSH_ORIGINAL_COMMAND":command})
        return r.returncode,json.loads(r.stdout)

    def frame(run_id, body, tag):
        i=gate.Intent(str(run_id),revision,"workflow_dispatch",f"assertion-memory-v0.0.{tag}","2","3","4",revision,digest(body))
        request={"op":"challenge","intent":asdict(i)}
        rc,reply=call(request)
        assert rc==0 and reply["status"]=="ok"
        nonce=reply["nonce"]
        claims=dict(iss=gate.ISSUER,aud=gate.audience(policy,i,nonce),sub=f"repo:{gate.REPOSITORY}:environment:{gate.ENV}",
          environment=gate.ENV,environment_node_id=policy.environment_node_id,repository=gate.REPOSITORY,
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
                for run_id, tag in ((13,2),(14,1)):
                    raw=base_fixture(qa,tag)
                    rc,receipt=call(frame(run_id,raw,tag),raw)
                    expected={"status":"ok","environment":"test","revision":revision,"sha256":digest(raw)}
                    assert (rc,receipt)==(0,expected), (rc,receipt)
                    active=f"{revision}-{digest(raw)}"
                    assert Path(release_core.current_target(hook.root)).name==active
                    assert hook.current()["Config"]["Labels"]["assertion.adapter.release"]==active
                    print(f"base test tag=assertion-memory-v0.0.{tag} activate=PASS receipt=PASS",flush=True)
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

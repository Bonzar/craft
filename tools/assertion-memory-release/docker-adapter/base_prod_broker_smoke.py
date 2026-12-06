"""Exercise the original configured Base PROD OIDC gate, with a fixture issuer."""
import base64
from functools import partial
import json
import os
from pathlib import Path
import pwd
import socket
import sqlite3
import subprocess
import sys
import tempfile
from threading import Thread

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from broker import Broker
import configured_base_prod_gate as gate
from receive_authorized import activate_exact
from authorizer import unix_peer_uid
from smoke import base_fixture, digest, fixture


def enc(raw):
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def enc_int(value):
    return enc(value.to_bytes((value.bit_length()+7)//8,"big"))


def run(root, image, qa, revision):
    hook=fixture(root/"prod","base","prod",image)
    peer=pwd.getpwnam("craft-operator")
    ep=root/"socket"
    ep.mkdir()
    os.chown(ep,0,peer.pw_gid)
    ep.chmod(0o750)
    socket_path=ep/"broker.sock"
    signer=rsa.generate_private_key(public_exponent=65537,key_size=2048)
    modulus=signer.public_key().public_numbers().n
    keys={"keys":[{"kid":"fixture","kty":"RSA","n":enc_int(modulus),"e":enc_int(65537)}]}
    policy=gate.Policy("7","69553180b5704350ed34ecdf1085789ecd96488a","fixture-vm",
                       f"repo:{gate.REPOSITORY}:environment:{gate.BASE.prod.environment}",
                       "EN_SYNTHETIC",frozenset({"8"}),mode="pinned_wrapper")
    raw=base_fixture(qa,1)
    state=root/"nonce.sqlite3"

    def serve_authorizer(server):
        with server, sqlite3.connect(state) as db:
            gate.serve_peer(server,policy,gate.Ledger(db),os.getuid(),unix_peer_uid,
                            lambda:keys,now=lambda:2000)

    def authorize(frame):
        client,server=socket.socketpair()
        worker=Thread(target=serve_authorizer,args=(server,))
        worker.start()
        try:
            with client, client.makefile("rb") as response:
                client.settimeout(5)
                client.sendall(json.dumps(frame).encode()+b"\n")
                return json.loads(response.readline(512))
        finally:
            worker.join()

    def read_binding():
        return json.loads((root/"forward-binding.json").read_text())

    def receive(stream):
        writer=partial(activate_exact,root=hook.root,config=hook.control,
                       hook=lambda _,action,release:hook(action,release),require_pending_binding=True)
        return gate.receive(stream,authorize,
                            lambda rev,sha,body:gate.activate_bound(rev,sha,body,writer,read_binding))

    def call(frame, body=b"", *, command="configured-prod-receive"):
        r=subprocess.run(["/usr/bin/setpriv",f"--reuid={peer.pw_uid}",f"--regid={peer.pw_gid}",
             "--clear-groups","--no-new-privs","/usr/bin/python3",str(Path(__file__).with_name("receiver_forward.py")),
             "base-prod",str(socket_path)],input=json.dumps(frame).encode()+b"\n"+body,capture_output=True,
             timeout=55,env={"PATH":"/usr/bin:/bin","PYTHONPATH":os.environ["PYTHONPATH"],"SSH_ORIGINAL_COMMAND":command})
        return r.returncode,json.loads(r.stdout)

    def frame(run_id, body, *, tag=1, sha=None, rev=revision, **claim_overrides):
        promotion=gate.Promotion(
            gate.BASE,gate.Original(f"assertion-memory-v0.0.{tag}",rev,"2","3","4","b"*64),
            revision,str(run_id),"6",gate.Content(sha or digest(body)),"workflow_dispatch")
        request={"op":"challenge","intent":gate.intent_document(promotion)}
        rc,reply=call(request)
        assert rc==0 and reply["status"]=="ok"
        nonce=reply["nonce"]
        claims=dict(iss=gate.ISSUER,aud=gate.audience(policy,promotion,nonce),sub=policy.subject,
          environment=gate.BASE.prod.environment,environment_node_id=policy.environment_node_id,
          repository=gate.REPOSITORY,repository_id=policy.repository_id,repository_owner="Bonzar",
          repository_owner_id=str(gate.OWNER_ID),workflow_ref=gate.WRAPPER,workflow_sha=revision,
          sha=revision,ref=gate.REF,ref_type="branch",run_attempt="1",run_id=promotion.run_id,
          event_name=promotion.trigger,runner_environment="github-hosted",actor_id="8",
          job_workflow_ref=gate.BASE.reusable_path+"@"+policy.control_sha,
          job_workflow_sha=policy.control_sha,iat=2000,nbf=1950,exp=2100)
        claims.update(claim_overrides)
        data=".".join(enc(json.dumps(x).encode()) for x in ({"alg":"RS256","kid":"fixture"},claims))
        token=data+"."+enc(signer.sign(data.encode(),padding.PKCS1v15(),hashes.SHA256()))
        return request|{"op":"confirm","nonce":nonce,"token":token}

    try:
        with Broker(socket_path,peer.pw_uid,peer.pw_gid,receive) as broker:
            t=Thread(target=broker.serve_forever,daemon=True)
            t.start()
            try:
                rc,receipt=call(frame(13,raw),raw)
                assert (rc,receipt)==(0,{"status":"ok","environment":"production",
                                        "revision":revision,"sha256":digest(raw)}), (rc,receipt)
                print("base prod activate=PASS receipt=PASS",flush=True)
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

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
import release_core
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
    bad=base_fixture(qa,2)
    state=root/"nonce.sqlite3"

    def dispatch(_,action,release):
        if release.name==f"{revision}-{digest(bad)}" and action=="smoke":
            hook.stop()
            raise RuntimeError("fixture readiness denied")
        hook(action,release)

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
                       hook=dispatch,require_pending_binding=True)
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
            revision,str(run_id),"6",gate.Content(sha or digest(body)),"workflow_run")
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
                for result in (call({},command="id"),call(frame(10,raw,environment=gate.BASE.test.environment),raw),
                   call(frame(16,raw,iss="https://fixture.invalid"),raw),
                   call(frame(17,raw,job_workflow_sha="0"*40),raw),
                   call(frame(11,raw,sha="0"*64),raw),call(frame(12,raw,rev="0"*40),raw)):
                    assert result[0]==1 and result[1]["status"]=="rejected"
                assert hook.current() is None
                first=frame(13,raw)
                rc,receipt=call(first,raw)
                assert rc==0 and receipt=={"status":"ok","environment":"production","revision":revision,"sha256":digest(raw)}
                previous=Path(release_core.current_target(hook.root)).name
                identity=hook.current()["Id"]
                assert call(first,raw)[0]==1
                assert call(frame(14,raw),raw)==(0,receipt) and hook.current()["Id"]==identity
                assert call(frame(15,bad,tag=2),bad)[0]==1
                assert Path(release_core.current_target(hook.root)).name==previous
                assert hook.current()["Config"]["Labels"]["assertion.adapter.release"]==previous
                assert not (hook.root/release_core.PENDING).exists()
                print("base prod nonroot→broker→docker pinned_oidc_fixture=PASS receipt=PASS replay=PASS "
                      "repeat=PASS rollback=PASS bad_command_issuer_child_sha_digest_revision_env=PASS",flush=True)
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

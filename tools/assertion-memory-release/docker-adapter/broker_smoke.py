"""Private broker proof; synthetic signing authority only."""
from functools import partial
import json
import os
from pathlib import Path
import pwd
import subprocess
import sys
import tempfile
from threading import Thread

from broker import Broker, serve_visual
import release_core
from smoke import digest, fixture, load_visual_receiver, visual_fixture
import visual_auth
import visual_policy


def exercise(root, lane, image):
    peer = pwd.getpwnam("craft-operator")
    scope = root/lane
    hook = fixture(scope,"visual",lane,image)
    key = scope/"control/sign"
    subprocess.run(["/usr/bin/ssh-keygen","-q","-t","ed25519","-N","","-f",str(key)],check=True)
    signers = scope/"control/allowed-signers"
    signers.write_text(f"visual-{lane} "+key.with_suffix(".pub").read_text())
    signers.chmod(0o600)
    proofkey=key.read_text()
    key.unlink()
    key.with_suffix(".pub").unlink()
    frontend=Path(__file__).with_name("receiver_forward.py")
    policy=visual_policy.make_hook(scope)
    visual_receiver=load_visual_receiver()
    revision="cbde1882bfd05423d022020b27872141cdedab58"
    current=visual_fixture("synthetic first")
    bad=visual_fixture("synthetic second")
    reject_digest=visual_policy.validate
    disruptive=None

    def deploy(stream, expected, *, root):
        def dispatch(action,target):
            policy(action,target)
            if action=="smoke" and expected==disruptive and target.name!=previous:
                hook.stop()
                raise RuntimeError("fixture readiness denied")
            hook(action,target)
        return release_core.deploy(stream,expected,root=root,spec=visual_policy.archive_spec(),
                validate=reject_digest,hook=dispatch,retained=visual_policy.retained)

    # Only the virtual receiver account can connect; the parent is root-owned.
    route_dir=root/f"socket-{lane}"
    route_dir.mkdir(mode=0o750)
    os.chown(route_dir,0,peer.pw_gid)
    os.chmod(route_dir,0o750)
    socket_path=route_dir/"broker.sock"
    receive=partial(serve_visual,receiver=visual_receiver.receive,lane=lane,signers=signers,
                    deploy=deploy,verify=visual_auth.verify_frame,pattern=visual_auth.COMMAND,state=scope)

    def call(command, payload=b"", uid=peer.pw_uid):
        return subprocess.run(["/usr/bin/setpriv",f"--reuid={uid}",f"--regid={peer.pw_gid}",
              "--clear-groups","--no-new-privs","/usr/bin/python3",str(frontend),f"visual-{lane}",str(socket_path)],
              input=payload,capture_output=True,timeout=50,
              env={"PATH":"/usr/bin:/bin","PYTHONPATH":os.environ["PYTHONPATH"],"SSH_ORIGINAL_COMMAND":command})

    def signed(raw, sha=None, *, wire_lane=lane, signed_revision=revision):
        command=f"deploy-visual {wire_lane} {revision} {sha or digest(raw)}"
        original=command.replace(revision,signed_revision)
        return call(command,visual_auth.sign(original,proofkey)+raw)

    try:
        with Broker(socket_path,peer.pw_uid,peer.pw_gid,receive) as server:
            thread=Thread(target=server.serve_forever,daemon=True)
            thread.start()
            try:
                for outcome in (call("id"),signed(current,"0"*64),
                                signed(current,wire_lane="prod" if lane=="test" else "test"),
                                signed(current,signed_revision="0"*40),
                                call(f"deploy-visual {lane} {revision} {digest(current)}",uid=65534)):
                    assert outcome.returncode==1 and json.loads(outcome.stdout)["status"]=="rejected"
                assert hook.current() is None and release_core.current_target(scope) is None
                result=signed(current)
                assert result.returncode==0,(result.stdout,result.stderr)
                receipt=json.loads(result.stdout)
                previous=receipt["release"]
                assert receipt=={"environment":lane,"revision":revision,"archive_sha256":digest(current),"release":previous}
                before=hook.current()["Id"]
                result=signed(current)
                assert result.returncode==0 and json.loads(result.stdout)==receipt and hook.current()["Id"]==before
                disruptive=digest(bad)
                failed=signed(bad)
                assert failed.returncode==1 and json.loads(failed.stdout)["status"]=="rejected"
                assert Path(release_core.current_target(scope)).name==previous
                assert hook.current()["Config"]["Labels"]["assertion.adapter.release"]==previous
                assert not (scope/release_core.PENDING).exists()
                print(f"visual {lane} nonroot→broker→docker receipt=PASS repeat=PASS rollback=PASS "
                      "bad_command_digest_revision_lane_uid=PASS",flush=True)
            finally:
                server.shutdown()
                thread.join()
    finally:
        hook.stop()


if __name__=="__main__":
    with tempfile.TemporaryDirectory(prefix="craft-broker-proof.",dir="/opt") as temp:
        root=Path(temp)
        root.chmod(0o755)
        for lane in ("test","prod"):
            exercise(root,lane,sys.argv[1])

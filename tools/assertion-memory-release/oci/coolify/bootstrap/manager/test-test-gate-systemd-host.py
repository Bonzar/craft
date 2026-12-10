from pathlib import Path
import json
import os
from types import SimpleNamespace
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import patch

HERE=Path(__file__).resolve().parent
R=runpy.run_path(str(HERE/"test-gate-systemd-host.py"))
STATE=R["STATE"]

class HostTest(unittest.TestCase):
    def test_revision_is_traversable_despite_umask_without_adopting_existing_private_or_link(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td).resolve(); ok=root/"new"
            prior=os.umask(0o077)
            try:
                R["secure_revision_directory"](ok,_fixture_uid=os.getuid())
                self.assertEqual(ok.stat().st_mode&0o777,0o755)
                R["secure_revision_directory"](ok,_fixture_uid=os.getuid())
                private=root/"old";private.mkdir(mode=0o700)
                with self.assertRaises(ValueError):
                    R["secure_revision_directory"](private,_fixture_uid=os.getuid())
                self.assertEqual(private.stat().st_mode&0o777,0o700)
                alias=root/"alias";alias.symlink_to(ok)
                with self.assertRaises(OSError):
                    R["secure_revision_directory"](alias,_fixture_uid=os.getuid())
            finally:os.umask(prior)

    def test_known_auto_restart_is_only_a_recovery_witness(self):
        old=b"old-unit"; new=b"new-unit"; old_gate=b"old-gate"; new_gate=b"new-gate"; sock=b"socket"
        digest=R["digest"]; base=R["PLAN"]
        marker=STATE["Marker"](digest(old),digest(new),digest(sock),"outside","restart_intent","cold_bootstrap",digest(old_gate),digest(new_gate))
        p=dict(front="/fixture/front",old_revision="pre",source="new",gate_sha256=marker.old_gate,
               service_sha256=marker.old,socket_sha256=marker.socket)
        h=R["Host"](p,runner=lambda _:None);h.marker=lambda:marker;h.outside=lambda:"outside"
        h._active_unit=lambda a,b:marker.target
        S=R["S"];T=R["T"]
        unit_common=lambda u:dict(Id=u,LoadState="loaded",DropInPaths="",FragmentPath=str(base["UNIT_DIR"]/u),
                                  NeedDaemonReload="no")
        svc=unit_common(S)|dict(ActiveState="activating",SubState="auto-restart",Result="exit-code",MainPID="0",ExecStart="")
        ss=unit_common(T)|dict(ActiveState="active",Listen=p["front"]+" (Stream)",Triggers=S)
        h.loaded=lambda u,*p:svc if u==S else ss
        cases={R["Q"]:new,base["UNIT_DIR"]/T:sock,base["REVISION_ROOT"]/"pre"/"gateway.py":old_gate,
               base["REVISION_ROOT"]/"new"/"gateway.py":new_gate}
        with patch.dict(h._witness.__globals__,{"read":cases.__getitem__}),patch.dict(base,{"front_socket":lambda _:None}):
            with self.assertRaisesRegex(ValueError,"Unknown in-flight"): h.witness()
            w=h.recovery_witness(marker)
            self.assertIsNone(w.running);self.assertTrue(w.accepting)
            svc["SubState"]="start-pre"
            with self.assertRaisesRegex(ValueError,"Unknown in-flight"): h.recovery_witness(marker)

    def test_mutation_commands_have_fixed_only_test_targets(self):
        calls=[]
        h=R["Host"]({},runner=lambda argv:calls.append(argv))
        h.stop_test_socket_and_service()
        h.reload_exact_test_unit()
        h.start_existing_test_socket_and_service()
        with self.assertRaises(ValueError): h._mutate("enable")
        with self.assertRaises(ValueError): h._show("craft-codex-base-prod@unexpected.service",("Id",))
        self.assertEqual(calls,[
            ["/usr/bin/systemctl","stop","craft-codex-base-test.socket","craft-codex-base-test.service"],
            ["/usr/bin/systemctl","daemon-reload"],
            ["/usr/bin/systemctl","start","craft-codex-base-test.socket","craft-codex-base-test.service"],
        ])

    def test_no_model_ready_witness_pins_service_process_and_invocation(self):
        argv=[];pid="1234"; inv="1"*32; expected="new"
        def call(args):
            argv.append(args)
            return json.dumps({"MESSAGE":R["READY"]}).encode()+b"\n"
        h=R["Host"]({},runner=call)
        h.marker=lambda:STATE["Marker"]("old",expected,"sock","outside","restart_intent","cold_bootstrap")
        h.witness=lambda:STATE["Witness"](expected,expected,expected,True,"sock","outside")
        h.loaded=lambda *a:dict(MainPID=pid,InvocationID=inv,ActiveState="active")
        h.require_read_only_health(expected)
        self.assertEqual(len(argv),1)
        self.assertEqual(argv[0][0],"/usr/bin/journalctl")
        self.assertIn("_SYSTEMD_UNIT=craft-codex-base-test.service",argv[0])
        self.assertIn("_SYSTEMD_INVOCATION_ID="+inv,argv[0])
        self.assertIn("_PID="+pid,argv[0])
        self.assertIn("MESSAGE="+R["READY"],argv[0])
        # A legacy predecessor rollback can only claim exact process/socket.
        argv.clear()
        h.witness=lambda:STATE["Witness"]("old","old","old",True,"sock","outside")
        h.require_read_only_health("old")
        self.assertEqual(argv,[])

    def test_own_forward_and_rollback_subprocess_budgets(self):
        h=R["Host"]({},runner=lambda _:None)
        env=R["Host"]._call.__globals__
        h._deadline=105
        with patch.object(env["time"],"monotonic",return_value=100), \
             patch.object(env["subprocess"],"check_output",return_value=b"") as call:
            h._call(["fixture"])
            self.assertEqual(call.call_args.kwargs["timeout"],5)
            h.begin_recovery_budget()
            self.assertEqual(h._deadline,135)
            h._call(["fixture"])
            self.assertEqual(call.call_args.kwargs["timeout"],15)
        with patch.object(env["time"],"monotonic",return_value=135), \
             patch.object(env["subprocess"],"check_output") as call:
            with self.assertRaises(TimeoutError): h._call(["fixture"])
            call.assert_not_called()

    def test_absent_state_stays_absent_without_exact_authority(self):
        h=R["Host"]({},runner=lambda _:None)
        g=R["Host"].bootstrap_state_if_absent.__globals__
        with tempfile.TemporaryDirectory() as td:
            root=Path(td).resolve()/"state"
            with patch.dict(g,{"STATE_DIR":root}),patch.object(os,"geteuid",return_value=12345):
                with self.assertRaisesRegex(ValueError,"rollout authority"):
                    h.bootstrap_state_if_absent(None)
            self.assertFalse(root.exists())
            with patch.dict(g,{"STATE_DIR":root}),patch.object(os,"geteuid",return_value=0), \
                patch.object(h,"_protected_state_parent",return_value=None), \
                patch.object(h,"_verify_predecessor_authority",side_effect=ValueError("wrong signed candidate")):
                with self.assertRaisesRegex(ValueError,"wrong signed candidate"):
                    h.bootstrap_state_if_absent(None)
            self.assertFalse(root.exists())

    def test_bootstrap_checks_exact_authority_before_creation_and_is_idempotent(self):
        h=R["Host"]({},runner=lambda _:None)
        g=R["Host"].bootstrap_state_if_absent.__globals__
        with tempfile.TemporaryDirectory() as td:
            root=Path(td).resolve()/"state"
            events=[]
            lst=Path.lstat
            def fixture_owner(path):
                s=lst(path)
                if path!=root:return s
                return SimpleNamespace(st_mode=s.st_mode,st_uid=0,st_gid=0)
            def authority(grant):
                self.assertFalse(root.exists())
                self.assertIs(grant,marker)
                events.append("approved")
            marker=object()
            with patch.dict(g,{"STATE_DIR":root,"fsync_parent":lambda p:events.append("fsynced")}), \
                 patch.object(os,"geteuid",return_value=0),patch.object(Path,"lstat",fixture_owner), \
                 patch.object(h,"_protected_state_parent",side_effect=lambda:events.append("parent_verified")), \
                 patch.object(h,"_verify_predecessor_authority",side_effect=authority):
                h.bootstrap_state_if_absent(marker)
                h.bootstrap_state_if_absent(marker)
            self.assertEqual(events,["parent_verified","approved","fsynced"])
            self.assertEqual(root.stat().st_mode&0o777,0o700)
            self.assertEqual(list(root.iterdir()),[])

    def test_existing_symlink_is_never_adopted_or_modified(self):
        h=R["Host"]({},runner=lambda _:None)
        g=R["Host"].bootstrap_state_if_absent.__globals__
        with tempfile.TemporaryDirectory() as td:
            other=Path(td).resolve()/"other"
            other.mkdir()
            root=other.parent/"state"
            root.symlink_to(other)
            with patch.dict(g,{"STATE_DIR":root}), \
                 patch.object(h,"_verify_predecessor_authority",side_effect=AssertionError("must not verify or alter target")):
                with self.assertRaisesRegex(ValueError,"Unexpected first TEST activation state"):
                    h.bootstrap_state_if_absent(None)
            self.assertTrue(root.is_symlink())
            self.assertEqual(list(other.iterdir()),[])

    def test_launcher_modes_never_fall_through_to_docker(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); helper=root/"python3"
            helper.write_text('#!/bin/sh\nprintf "%s\\n" "$*"\n')
            helper.chmod(0o700)
            env=dict(PATH=f"{root}:{os.defpath}",CRAFT_TEST_GATE_PIN_FILE="/fixture/pin",
                     CRAFT_TEST_GATE_RELEASE_DIR="/fixture/release",CRAFT_TEST_GATE_COLD_GRANT_FILE="/fixture/grant")
            plan=subprocess.run(["bash",str(HERE/"start.sh"),"--plan-test-gate-capsule"],env=env,capture_output=True,text=True)
            self.assertEqual(plan.stdout.strip(),"-B manager/plan-test-gate-capsule.py /fixture/pin /fixture/release")
            self.assertEqual(plan.returncode,0)
            default=subprocess.run(["bash",str(HERE/"start.sh")],env=env,capture_output=True,text=True)
            self.assertNotEqual(default.returncode,0)
            self.assertFalse(default.stdout)
            for mode,args in (("apply","apply /fixture/pin /fixture/release /fixture/grant"),("recover","recover /fixture/pin")):
                command=["bash",str(HERE/"start.sh"),f"--{mode}-test-gate-capsule"]
                got=subprocess.run(command,env=env,capture_output=True,text=True)
                self.assertEqual(got.returncode,0,got.stderr)
                self.assertEqual(got.stdout.strip(),"-I -B manager/test-gate-systemd-host.py "+args)
                got=subprocess.run(command+["--test-lane"],env=env,capture_output=True)
                self.assertEqual(got.returncode,2)
                self.assertFalse(got.stdout)

if __name__=="__main__":unittest.main()

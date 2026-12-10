"""Required Ubuntu Actions-only fixture: real systemd, no product units/providers."""
from contextlib import contextmanager
import hashlib
from pathlib import Path
import os
import re
import runpy
import subprocess
import sys
import tempfile
import time
import unittest
import uuid

HERE=Path(__file__).resolve().parent
D=runpy.run_path(str(HERE/"test-gate-systemd-host.py"))
S=D["STATE"]
H=S["Witness"]
J=D["DB"]["Journal"]
P=D["PLAN"]
SYSTEMD="/usr/bin/systemctl"
JOURNAL="/usr/bin/journalctl"
RUN="/run/systemd/system"
LIVE=(D["S"],D["T"])
OUTSIDE="fixture-no-other-service"
OLD_READY="FIXTURE_COLD_GATE_OLD"
READY=D["READY"]

def sha(body): return hashlib.sha256(body).hexdigest()
class Crash(BaseException): pass

class LinuxFixture:
    def __init__(self, temp):
        self.temp=Path(temp).resolve()
        self.nonce=uuid.uuid4().hex
        self.unit_name="craft-cold-gate-github-fixture-"+self.nonce
        self.service,self.socket=self.unit_name+".service",self.unit_name+".socket"
        self.host=D["Host"]({},runner=self.translate)
        self.work=self.temp/"s.sock"
        self.here=Path(RUN)/self.service
        self.sock_unit=Path(RUN)/self.socket
        self.drop_dir=self.here.with_suffix(".service.d")
        self.fault=""
        self.oldbody=self.fixture_script("old",OLD_READY)
        self.newbody=self.fixture_script("candidate",READY)
        self.units={sha(x):x for x in (self.oldbody,self.newbody)}
        self.old,self.next=sha(self.oldbody),sha(self.newbody)
        self.sock=(f"[Unit]\nBefore={self.service}\n[Socket]\nListenStream={self.work}\n"
                   f"Service={self.service}\nAccept=no\nRemoveOnStop=yes\n").encode()
        self.sock_sha=sha(self.sock)
        journal=self.temp/"journal"
        journal.mkdir(mode=0o700)
        self.j=J(journal,S["Marker"],owner=os.getuid(),_fixture_parent=self.temp)
        self.calls=[]

    def fixture_script(self,name,msg):
        root=self.temp
        if name=="candidate":
            root=root/"candidate-revision"
            previous=os.umask(0o077)
            try: D["secure_revision_directory"](root,_fixture_uid=os.getuid())
            finally: os.umask(previous)
            self.expected((root.stat().st_mode&0o777)==0o755)
        script=root/(name+".py")
        script.write_text("import signal,socket\n"
                          "s=socket.socket(fileno=3)\n"
                          "assert s.family==socket.AF_UNIX and s.getsockopt(socket.SOL_SOCKET,socket.SO_ACCEPTCONN)==1\n"
                          f"print({msg!r},flush=True)\n"
                          "while True: signal.pause()\n")
        restart="Restart=always\nRestartSec=6s\n" if name=="candidate" else ""
        return (f"[Service]\nType=simple\nUser={os.getuid()}\nGroup={os.getgid()}\n"
                f"NoNewPrivileges=yes\n{restart}ExecStart=/usr/bin/python3 -I -B {script}\n").encode()

    def sudo(self, argv, *, timeout=15):
        return subprocess.check_output(["sudo","--non-interactive","--",*argv],
                                       stderr=subprocess.STDOUT,timeout=timeout)

    def translate(self,argv):
        # The real adapter must ask for two exact official TEST units. Only
        # after validating the whole operation does this required CI transport
        # map them to its two unique fixture names.
        self.calls.append(tuple(argv))
        service,socket=self.service,self.socket
        mapped={LIVE[0]:service,LIVE[1]:socket}
        if argv in ([SYSTEMD,"stop",LIVE[1],LIVE[0]],[SYSTEMD,"start",LIVE[1],LIVE[0]]):
            return self.sudo([SYSTEMD,argv[1],socket,service])
        if argv==[SYSTEMD,"daemon-reload"]:
            return self.sudo(argv)
        if argv[:3]==[SYSTEMD,"show","--no-pager"] and argv[-1] in mapped and all(
            re.fullmatch(r"--property=[A-Za-z]+",arg) for arg in argv[3:-1]
        ):
            return self.sudo([*argv[:-1],mapped[argv[-1]]])
        if argv[:5]==[JOURNAL,"--no-pager","--quiet","--lines=1","--output=json"] and             argv[5]=="--output-fields=MESSAGE" and argv[6]=="_SYSTEMD_UNIT="+LIVE[0] and             re.fullmatch(r"_SYSTEMD_INVOCATION_ID=[0-9a-f]{32}",argv[7]) and             re.fullmatch(r"_PID=[1-9][0-9]*",argv[8]) and argv[9]=="MESSAGE="+READY and len(argv)==10:
            return self.sudo([*argv[:6],"_SYSTEMD_UNIT="+service,*argv[7:]])
        raise AssertionError("Fixture saw unexpected service or subprocess argv")

    def put(self, name, content):
        allowed={self.here,self.sock_unit,self.drop_dir/"99-fixture.conf"}
        assert name in allowed
        p=self.temp/"put"
        p.write_bytes(content)
        self.sudo(["/usr/bin/install","-m","0644",str(p),str(name)])

    def dropin(self):
        self.sudo(["/usr/bin/mkdir","--",str(self.drop_dir)])
        self.put(self.drop_dir/"99-fixture.conf",b"[Service]\nTimeoutStopSec=2s\n")
        self.host.reload_exact_test_unit()

    def start(self):
        if self.here.exists() or self.sock_unit.exists() or self.drop_dir.exists():
            raise AssertionError("Fixture unit names not fresh")
        self.put(self.here,self.oldbody)
        self.put(self.sock_unit,self.sock)
        self.host.reload_exact_test_unit()
        self.host.start_existing_test_socket_and_service()
        # Wait for the old fixture executable, not a queued Type=simple PID.
        for _ in range(40):
            try:
                if self.witness().running==self.old: break
            except (ValueError,FileNotFoundError,StopIteration): pass
            time.sleep(0.05)
        else: raise ValueError("Old fixture executable did not appear")

    def cleanup(self):
        # Never disable, mask, enable or remove anything outside two unique
        # generated /run fixture entries.
        self.host.stop_test_socket_and_service()
        self.sudo(["/usr/bin/rm","-f","--",str(self.here),str(self.sock_unit),str(self.drop_dir/"99-fixture.conf")])
        if self.drop_dir.exists(): self.sudo(["/usr/bin/rmdir","--",str(self.drop_dir)])
        self.host.reload_exact_test_unit()

    def checkpoint(self,stage):
        if self.fault==stage: raise Crash(stage)

    def test_activation_lock(self): return self.j.test_activation_lock()
    def read_durable_marker(self): return self.j.read_durable_marker()
    def write_durable_marker(self,m): return self.j.write_durable_marker(m)
    def clear_durable_marker(self): return self.j.clear_durable_marker()
    def validate_activation_authority(self,grant):
        if (grant.old,grant.target,grant.socket,grant.outside,grant.mode)!=(self.old,self.next,self.sock_sha,OUTSIDE,"cold_bootstrap"):
            raise ValueError("Fixture rejected unsafe grant")
    def begin_recovery_budget(self): self.host.begin_recovery_budget()
    def stop_test_socket_and_service(self):
        self.host.stop_test_socket_and_service()
        self.checkpoint("stopped")
    def install_exact_unit(self,h):
        self.put(self.here,self.units[h])
        self.checkpoint("swapped")
    def reload_exact_test_unit(self):
        self.host.reload_exact_test_unit()
        self.checkpoint("reloaded")
    def start_existing_test_socket_and_service(self):
        self.host.start_existing_test_socket_and_service()
        self.checkpoint("started")

    def recovery_witness(self, marker):
        service=self.host.loaded(LIVE[0],"ActiveState","SubState","Result","MainPID")
        if service["ActiveState"]=="activating":
            sock=self.host.loaded(LIVE[1],"ActiveState")
            self.expected((service["SubState"],service["Result"],service["MainPID"],sock["ActiveState"],marker.phase)
                          ==("auto-restart","exit-code","0","active","restart_intent"))
        return self.witness()

    def witness(self):
        get=self.host.loaded
        service=get(LIVE[0],"ActiveState","ExecStart","MainPID","InvocationID")
        socket=get(LIVE[1],"ActiveState","Listen","Triggers")
        if service["DropInPaths"] or socket["DropInPaths"]:
            raise ValueError("Unexpected TEST fixture drop-in")
        self.expected(service["Id"]==self.service and socket["Id"]==self.socket and
                      service["FragmentPath"]==str(self.here) and socket["FragmentPath"]==str(self.sock_unit)
                      and socket["Triggers"]==self.service and socket["Listen"]==str(self.work)+" (Stream)")
        disk=sha(self.here.read_bytes())
        loaded=next(h for h,p in self.units.items() if " ; argv[]="+D["Host"]._line(p)+" ; " in service["ExecStart"])
        pid=int(service["MainPID"])
        running=None
        if pid:
            cmd=Path(f"/proc/{pid}/cmdline").read_bytes().rstrip(b"\0").split(b"\0")
            running=next((h for h,p in self.units.items() if D["Host"]._line(p).encode().split()==cmd),None)
            if running is None: raise D["StartingProcess"]("Fixture process still starting")
        return H(disk,loaded,running,socket["ActiveState"]=="active",sha(self.sock_unit.read_bytes()),OUTSIDE)

    @staticmethod
    def expected(condition):
        if not condition: raise ValueError("Real fixture systemd witness changed")

    def require_read_only_health(self,h):
        self.host.marker=self.read_durable_marker
        self.host.witness=self.witness
        self.host.require_read_only_health(h)

    def grant(self, deadline=None):
        return S["Grant"](self.old,self.next,self.sock_sha,OUTSIDE,deadline or time.monotonic()+45,"cold_bootstrap")

class LinuxTests(unittest.TestCase):
    def setUp(self):
        self.tmp=self.enterContext(tempfile.TemporaryDirectory(prefix="craft-cold-gate-ci."))
        self.f=LinuxFixture(self.tmp)
        self.addCleanup(self.f.cleanup)
        self.f.start()

    def test_real_systemd_ready_requires_matching_invocation_and_witness(self):
        self.assertEqual(S["activate"](self.f,self.f.grant()),"committed")
        self.assertEqual(self.f.witness().running,self.f.next)
        queries=[a for a in self.f.calls if a[0]==JOURNAL]
        self.assertGreater(len(queries),0)
        actual=self.f.host.loaded(LIVE[0],"MainPID","InvocationID")
        self.assertIn("_PID="+actual["MainPID"],queries[-1])
        self.assertIn("_SYSTEMD_INVOCATION_ID="+actual["InvocationID"],queries[-1])

    def test_real_active_dropin_denies_before_stop(self):
        self.f.dropin()
        before=self.f.here.read_bytes()
        with self.assertRaisesRegex(ValueError,"drop-in"): S["activate"](self.f,self.f.grant())
        self.assertEqual(self.f.here.read_bytes(),before)
        self.assertNotIn((SYSTEMD,"stop",LIVE[1],LIVE[0]),self.f.calls)

    def test_real_successful_rollback_after_started_candidate(self):
        self.f.fault="started"
        with self.assertRaises(Crash): S["activate"](self.f,self.f.grant())
        self.f.fault=""
        self.assertEqual(S["activate"](self.f,None),"rolled_back")
        self.assertEqual(self.f.witness(),H(self.f.old,self.f.old,self.f.old,True,self.f.sock_sha,OUTSIDE))

    def test_real_candidate_permission_error_enters_auto_restart_and_recovers_exact_old(self):
        f=self.f
        # Exact failure shape: non-root runtime cannot open candidate. Original
        # service bytes remain available and independent of this fixture file.
        (f.temp/"candidate-revision"/"candidate.py").chmod(0o000)
        f.fault="started"
        with self.assertRaises(Crash): S["activate"](f,f.grant())
        f.fault=""
        for _ in range(80):
            x=f.host.loaded(LIVE[0],"ActiveState","SubState","Result","MainPID")
            if (x["ActiveState"],x["SubState"],x["Result"],x["MainPID"])==("activating","auto-restart","exit-code","0"):
                break
            time.sleep(0.05)
        else: self.fail("Real candidate never entered exact restart-backoff state")
        self.assertEqual(S["activate"](f,None),"rolled_back")
        self.assertEqual(f.witness(),H(f.old,f.old,f.old,True,f.sock_sha,OUTSIDE))
        with f.j.test_activation_lock():self.assertIsNone(f.j.read_durable_marker())

    def test_real_delayed_stage_reserves_rollback_without_starting_candidate(self):
        f=self.f; now=[1.0]
        original=f.reload_exact_test_unit
        def delayed():
            original()
            if f.here.read_bytes()==f.newbody: now[0]=100.0
        f.reload_exact_test_unit=delayed
        with self.assertRaisesRegex(ValueError,"window elapsed before candidate"):
            S["activate"](f,f.grant(deadline=50),clock=lambda:now[0])
        self.assertEqual(f.witness(),H(f.old,f.old,f.old,True,f.sock_sha,OUTSIDE))
        self.assertFalse(any(a[0]==JOURNAL for a in f.calls))

    def test_timed_out_stop_response_recovers_exact_old_state(self):
        f=self.f
        normal_stop=f.stop_test_socket_and_service
        def unresponsive():
            normal_stop()
            raise subprocess.TimeoutExpired("fixture-only",15)
        f.stop_test_socket_and_service=unresponsive
        with self.assertRaises(subprocess.TimeoutExpired): S["activate"](f,f.grant())
        self.assertEqual(f.witness(),H(f.old,f.old,f.old,True,f.sock_sha,OUTSIDE))
        with f.j.test_activation_lock(): self.assertIsNone(f.j.read_durable_marker())

if __name__=="__main__":
    if not (sys.platform=="linux" and os.environ.get("GITHUB_ACTIONS")=="true"
            and os.environ.get("RUNNER_OS")=="Linux" and Path(RUN).is_dir()):
        raise SystemExit("Required isolated Ubuntu GitHub Actions systemd fixture")
    unittest.main()

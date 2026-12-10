"""Fixed, root-only host capabilities for the Manager cold TEST gate installer."""
from hashlib import sha256
import json
import sys
import os
from pathlib import Path
import re
import runpy
import stat
import subprocess
import tempfile
import time

HERE=Path(__file__).resolve().parent
PLAN=runpy.run_path(str(HERE/"plan-test-gate-capsule.py"))
STATE=runpy.run_path(str(HERE/"test-gate-activation-state.py"))
AUTH=runpy.run_path(str(HERE/"test-gate-cold-authority.py"))
DB=runpy.run_path(str(HERE/"test-gate-activation-journal.py"))
S,T=PLAN["SERVICE"],PLAN["SOCKET"]
Q=PLAN["UNIT_DIR"]/S
OUTSIDE=("craft-codex-base-prod.service","craft-codex-base-prod.socket","craft-codex.service")
ALLOWED=(S,T,*OUTSIDE)
STATE_DIR=PLAN["PENDING"].parent
READY="CRAFT_TEST_NATIVE_GATE_READY_V1"
SYS="/usr/bin/systemctl"
LOG="/usr/bin/journalctl"
PINNED_REQUIREMENTS="e860178e835770a7c017f2254b491ec1a4e6d5d2fe31978336ebdda6fd01714d"
HEX=re.compile(r"[0-9a-f]{64}\Z")
INV=re.compile(r"[0-9a-f]{32}\Z")

class StartingProcess(ValueError):
    pass


def digest(data): return sha256(data).hexdigest()


def read(path, **kw): return PLAN["guarded_bytes"](path,**kw)


def fsync_parent(path):
    fd=os.open(path.parent,os.O_DIRECTORY|os.O_RDONLY|os.O_NOFOLLOW)
    try: os.fsync(fd)
    finally: os.close(fd)


def atomic_bytes(path, body, mode, *, exclusive=False):
    path=Path(path)
    fd,name=tempfile.mkstemp(prefix=".craft-gate.",dir=path.parent)
    try:
        os.fchmod(fd,mode)
        with os.fdopen(fd,"wb") as f:
            f.write(body); f.flush(); os.fsync(f.fileno())
        if exclusive:
            os.link(name,path,follow_symlinks=False)
            os.unlink(name)
        else:
            os.replace(name,path)
        fsync_parent(path)
    finally:
        try: os.unlink(name)
        except FileNotFoundError: pass

def secure_revision_directory(target, *, _fixture_uid=None):
    """Own creation; never adopt an existing restrictive or redirected tree."""
    uid=0 if _fixture_uid is None else _fixture_uid
    parent=target.parent
    if parent.resolve(strict=True)!=parent or parent.stat().st_uid!=uid or parent.stat().st_mode&0o022:
        raise ValueError("Untrusted existing TEST revision tree")
    created=False
    try:
        target.mkdir(mode=0o700)
        created=True
    except FileExistsError:
        pass
    fd=os.open(target,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC)
    try:
        opened=os.fstat(fd)
        if not stat.S_ISDIR(opened.st_mode) or opened.st_uid!=uid or (uid==0 and opened.st_gid!=0):
            raise ValueError("Wrong TEST revision directory owner")
        if created:
            os.fchmod(fd,0o755)
            os.fsync(fd)
        last=target.lstat()
        if ((last.st_dev,last.st_ino)!=(opened.st_dev,opened.st_ino)
                or target.resolve(strict=True)!=target or stat.S_IMODE(last.st_mode)!=0o755):
            raise ValueError("TEST revision directory must be exactly traversable")
    finally:
        os.close(fd)
    if created:fsync_parent(target)


class Host:
    def __init__(self,pins,*,runner=None):
        if os.geteuid()!=0 and runner is None: raise ValueError("Existing root Manager rollout authority required")
        self.p=pins
        self._runner=runner or self._call
        self._data=None
        self._deadline=None
        self._fixture=runner is not None

    def _call(self,args):
        left=15 if self._deadline is None else self._deadline-time.monotonic()
        if left<=0:
            raise TimeoutError("TEST subprocess budget elapsed")
        return subprocess.check_output(args,timeout=min(15,left),stderr=subprocess.DEVNULL,
                                       env={"PATH":"/usr/bin:/bin","LANG":"C","LC_ALL":"C"})

    def _show(self,unit,properties):
        if unit not in ALLOWED: raise ValueError("Unknown systemd unit")
        raw=self._runner([SYS,"show","--no-pager",*("--property="+p for p in properties),unit])
        rows=[line.split("=",1) for line in raw.decode("ascii").splitlines()]
        values=dict(rows)
        if len(rows)!=len(properties) or set(values)!=set(properties):
            raise ValueError("Unexpected systemd witness")
        return values

    def _mutate(self, operation):
        method={"stop": [SYS,"stop",T,S],
                "start": [SYS,"start",T,S],
                "reload": [SYS,"daemon-reload"]}.get(operation)
        if method is None: raise ValueError("Unsupported TEST gate operation")
        return self._runner(method)

    def loaded(self,unit,*props):
        return self._show(unit,("Id","LoadState","DropInPaths","FragmentPath","NeedDaemonReload",*props))

    def outside(self):
        rows=[]
        for unit in OUTSIDE:
            specific=("Listen","Triggers") if unit.endswith(".socket") else ("MainPID","ExecMainStartTimestampMonotonic","InvocationID")
            x=self.loaded(unit,"ActiveState",*specific)
            if x["Id"]!=unit or x["LoadState"]!="loaded" or x["NeedDaemonReload"]!="no" or x["DropInPaths"]:
                raise ValueError("Outside TEST boundary uncertain")
            f=Path(x["FragmentPath"])
            if f.parent not in (Path("/etc/systemd/system"),Path("/usr/lib/systemd/system"),Path("/lib/systemd/system")):
                raise ValueError("Unexpected outside unit witness path")
            rows.append([unit,x,digest(read(f))])
        return digest(json.dumps(rows,sort_keys=True,separators=(",",":")).encode("ascii"))

    def _backup(self,h):
        if not HEX.fullmatch(h): raise ValueError("Unknown exact TEST unit witness")
        return STATE_DIR/("test-unit-"+h)

    @staticmethod
    def _line(data):
        return PLAN["_one"](data.decode("ascii").splitlines(),"ExecStart=")

    def _active_unit(self,cmd,disk):
        choices={digest(disk):disk}
        if self.marker():
            mark=self.marker()
            choices|={h:read(self._backup(h), modes=(0o600,)) for h in (mark.old,mark.target)}
        for sha,blob in choices.items():
            if f" ; argv[]={self._line(blob)} ; " in cmd and cmd.count("argv[]=")==1 and sha==digest(blob):
                return sha
        raise ValueError("Unknown loaded TEST unit generation")

    def witness(self):
        return self._witness()

    def recovery_witness(self, exact_marker):
        if self.marker()!=exact_marker:
            raise ValueError("Changed TEST recovery marker")
        return self._witness(recovery=exact_marker)

    def _witness(self, *, recovery=None):
        w=self.loaded(S,"ActiveState","SubState","Result","ExecStart","MainPID","InvocationID","ExecMainStartTimestampMonotonic")
        sock=self.loaded(T,"ActiveState","Listen","Triggers")
        for x,n in ((w,S),(sock,T)):
            if (x["Id"],x["LoadState"],x["DropInPaths"],x["FragmentPath"])!=(n,"loaded","",str(PLAN["UNIT_DIR"]/n)):
                raise ValueError("TEST unit identity drifted")
        if sock["NeedDaemonReload"]!="no" or (sock["Listen"],sock["Triggers"])!=(self.p["front"]+" (Stream)",S):
            raise ValueError("TEST socket identity drifted")
        auto_retry=(w["ActiveState"],w["SubState"],w["Result"],w["MainPID"],sock["ActiveState"])==(
            "activating","auto-restart","exit-code","0","active")
        if (w["ActiveState"],sock["ActiveState"]) not in {
            ("active","active"),("inactive","inactive"),("inactive","active"),("active","inactive"),
            ("failed","inactive"),("failed","active")
        } and not (auto_retry and recovery is not None and recovery.phase=="restart_intent" and recovery.mode=="cold_bootstrap"):
            raise ValueError("Unknown in-flight TEST service condition")
        disk=read(Q)
        h=digest(disk)
        marker=self.marker()
        if marker:
            prior=PLAN["OLD_GATE"] if self.p["old_revision"] is None else PLAN["REVISION_ROOT"]/self.p["old_revision"]/"gateway.py"
            next_gate=PLAN["REVISION_ROOT"]/self.p["source"]/"gateway.py"
            if digest(read(prior))!=marker.old_gate or digest(read(next_gate))!=marker.target_gate:
                raise ValueError("Frozen predecessor or candidate gate bytes drifted")
            if marker.old_gate!=self.p["gate_sha256"] or marker.old!=self.p["service_sha256"] or marker.socket!=self.p["socket_sha256"]:
                raise ValueError("Recovery pins differ from original transaction")
        loaded=self._active_unit(w["ExecStart"],disk)
        if auto_retry and (marker!=recovery or h!=recovery.target or loaded!=h):
            raise ValueError("Restarting TEST process is not the durable exact candidate")
        allowed_reload=("no",) if loaded==h else ("no","yes") if marker else ()
        if w["NeedDaemonReload"] not in allowed_reload:
            raise ValueError("Unexpected TEST unit loaded/disk mismatch")
        started=w["ActiveState"]=="active"
        accepting=sock["ActiveState"]=="active"
        if accepting: PLAN["front_socket"](self.p["front"])
        if bool(int(w["MainPID"]))!=started:
            raise ValueError("Unexpected TEST process witness")
        # Running identity is checked against the effective process, not merely
        # relabeled with the currently loaded unit after daemon-reload.
        effective=None
        if started:
            pid=int(w["MainPID"])
            argv=Path(f"/proc/{pid}/cmdline").read_bytes()
            for sh in {h,loaded,*self.generations()}:
                body=disk if sh==h else read(self._backup(sh),modes=(0o600,))
                if argv.rstrip(b"\0").split(b"\0")==self._line(body).encode("ascii").split():
                    effective=sh; break
            if effective is None: raise StartingProcess("Unknown running TEST process generation")
        return STATE["Witness"](h,loaded,effective,accepting,digest(read(PLAN["UNIT_DIR"]/T)),self.outside())

    def marker(self): return self.journal.read_durable_marker()
    def generations(self):
        m=self.marker()
        return (m.old,m.target) if m is not None else ()
    def read_durable_marker(self): return self.marker()
    def write_durable_marker(self,m): return self.journal.write_durable_marker(m)
    def clear_durable_marker(self): return self.journal.clear_durable_marker()
    def test_activation_lock(self):
        self.journal=DB["Journal"](STATE_DIR,STATE["Marker"])
        return self.journal.test_activation_lock()
    def begin_recovery_budget(self): self._deadline=time.monotonic()+35
    def stop_test_socket_and_service(self): self._mutate("stop")
    def reload_exact_test_unit(self): self._mutate("reload")
    def start_existing_test_socket_and_service(self): self._mutate("start")

    def install_exact_unit(self,h):
        body=read(self._backup(h),modes=(0o600,))
        if digest(body)!=h or h not in self.generations(): raise ValueError("Rollback unit is unrecognized")
        existing=digest(read(Q))
        if existing not in self.generations():
            raise ValueError("Unexpected TEST disk bytes")
        atomic_bytes(Q,body,0o644)

    def require_read_only_health(self,h):
        mark=self.marker()
        end=time.monotonic()+8
        while time.monotonic()<end:
            main=self.loaded(S,"MainPID","InvocationID","ActiveState")
            if main["ActiveState"]!="active" or not (re.fullmatch(r"[1-9][0-9]*",main["MainPID"]) and INV.fullmatch(main["InvocationID"])):
                time.sleep(0.15)
                continue
            if mark is not None and h==mark.target:
                query=[LOG,"--no-pager","--quiet","--lines=1","--output=json","--output-fields=MESSAGE",
                       "_SYSTEMD_UNIT="+S,"_SYSTEMD_INVOCATION_ID="+main["InvocationID"],"_PID="+main["MainPID"],
                       "MESSAGE="+READY]
                reports=self._runner(query).splitlines()
                if len(reports)!=1 or json.loads(reports[0]).get("MESSAGE")!=READY:
                    time.sleep(0.15)
                    continue
            # Type=simple starts before the candidate is known to own FD3. The
            # candidate must first emit READY from the actual invocation.
            if self.loaded(S,"MainPID","InvocationID","ActiveState")!=main:
                time.sleep(0.15)
                continue
            try:
                w=self.witness()
            except (StartingProcess,FileNotFoundError):
                time.sleep(0.15)
                continue
            if w.running!=h or not w.accepting:
                raise ValueError("TEST process is not the expected generation")
            return
        raise ValueError("Exact TEST gate readiness signal not observed")

    def retain(self,path,blob,mode):
        if os.path.lexists(path):
            if read(path,modes=(mode,))!=blob: raise ValueError("Existing activated material does not match")
        else:
            atomic_bytes(path,blob,mode,exclusive=True)

    def attach_release(self,assets,operator_grant,*,handoff=None):
        self._data=(Path(assets),operator_grant,handoff)

    def _verify_predecessor_authority(self,grant):
        if self._data is None or grant.mode!="cold_bootstrap":
            raise ValueError("No autonomous/warm activation supported")
        directory,operator_grant,handoff=self._data
        if grant!=AUTH["admission"](operator_grant,self.p,wall_now=self._wall,monotonic_now=self._mono,grant_type=STATE["Grant"]):
            raise ValueError("Changed TEST activation permit")
        if time.monotonic()>=grant.deadline:
            raise ValueError("TEST rollout deadline elapsed")
        if handoff is None:
            receipt_data,capsule=PLAN["verify_release"](directory,self.p)
        else:
            receipt_data,capsule=PLAN["verify_release"](directory,self.p,handoff=handoff)
        PLAN["check_installed"](self.p)
        old=read(Q)
        new=AUTH["candidate_unit"](old,self.p)
        if (digest(old),digest(new))!=(grant.old,grant.target) or self.outside()!=grant.outside:
            raise ValueError("Candidate, previous unit, or outside bytes not approved")
        import io
        import tarfile
        with tarfile.open(fileobj=io.BytesIO(capsule),mode="r:gz") as t:
            gate=t.extractfile("gateway.py").read()
            deps=t.extractfile("requirements.txt").read()
        if digest(gate)!=grant.target_gate or digest(deps)!=PINNED_REQUIREMENTS:
            raise ValueError("Unapproved candidate gateway bytes or dependency change")
        manifest=PLAN["AUTH"]["inspect_bytes"](capsule,self.p["source"])
        receipt=PLAN["AUTH"]["json_bytes"](receipt_data)
        if manifest!=receipt["gate_test_capsule"] or digest(capsule)!=manifest["transfer_sha256"]:
            raise ValueError("Candidate capsule drifted")
        if time.monotonic()>=grant.deadline:
            raise ValueError("TEST rollout deadline elapsed after signed predecessor and candidate checks")
        return old,new,gate

    @staticmethod
    def _protected_state_parent():
        parent=STATE_DIR.parent
        if parent.resolve(strict=True)!=parent:
            raise ValueError("Untrusted TEST activation state parent")
        for entry in (parent,*parent.parents):
            m=entry.lstat()
            if not stat.S_ISDIR(m.st_mode) or (m.st_uid,m.st_gid)!=(0,0) or stat.S_IMODE(m.st_mode)&0o022:
                raise ValueError("Untrusted TEST activation state ancestry")

    @staticmethod
    def _validate_bootstrap_state():
        m=STATE_DIR.lstat()
        if (not stat.S_ISDIR(m.st_mode) or (m.st_uid,m.st_gid)!=(0,0)
            or stat.S_IMODE(m.st_mode)!=0o700 or STATE_DIR.resolve(strict=True)!=STATE_DIR):
            raise ValueError("Unexpected first TEST activation state directory")

    def bootstrap_state_if_absent(self,grant):
        # Only the packaged apply CLI calls this, after parsing its explicit
        # cold grant. Neither a read-only plan nor recovery initializes state.
        if os.path.lexists(STATE_DIR):
            self._validate_bootstrap_state()
            return
        if os.geteuid()!=0:
            raise ValueError("Existing root Manager rollout authority required")
        self._protected_state_parent()
        self._verify_predecessor_authority(grant)
        try:
            STATE_DIR.mkdir(mode=0o700)
        except FileExistsError:
            # A simultaneous, independently authorized launch may win mkdir.
            # Both subsequent operations still take the same Journal lock.
            pass
        self._validate_bootstrap_state()
        fsync_parent(STATE_DIR)

    def require_runtime_candidate_read(self,path,grant):
        live=self.loaded(S,"MainPID","InvocationID","ActiveState")
        if self.witness().running!=grant.old or live["ActiveState"]!="active" or not re.fullmatch(r"[1-9][0-9]*",live["MainPID"]):
            raise ValueError("No exact predecessor runtime account")
        status=Path("/proc")/live["MainPID"]/"status"
        rows={k:v.split() for line in status.read_text().splitlines()
              if ":" in line for k,v in (line.split(":",1),) if k in {"Uid","Gid","Groups"}}
        u=tuple(map(int,rows["Uid"]));g=tuple(map(int,rows["Gid"]))
        groups=list(map(int,rows.get("Groups",[])))
        if len(u)!=4 or len(g)!=4 or len(set(u))!=1 or u[0]<=0 or len(set(g))!=1 or g[0]<=0:
            raise ValueError("Unexpected predecessor process credentials")
        child=os.fork()
        if child==0:
            try:
                os.setgroups(groups);os.setgid(g[0]);os.setuid(u[0])
                fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
                with os.fdopen(fd,"rb") as f:
                    a=os.fstat(f.fileno())
                    if (not stat.S_ISREG(a.st_mode) or a.st_uid!=0 or stat.S_IMODE(a.st_mode)!=0o644
                            or digest(f.read(262145))!=grant.target_gate):os._exit(2)
                os._exit(0)
            except BaseException:
                os._exit(2)
        deadline=time.monotonic()+3
        while True:
            settled,result=os.waitpid(child,os.WNOHANG)
            if settled:
                break
            if time.monotonic()>=deadline:
                try:os.kill(child,9)
                except ProcessLookupError:pass
                os.waitpid(child,0)
                raise ValueError("TEST runtime read check exceeded local budget")
            time.sleep(0.025)
        if result!=0 or self.loaded(S,"MainPID","InvocationID","ActiveState")!=live:
            raise ValueError("Actual TEST runtime cannot read exact staged candidate")

    def validate_activation_authority(self,grant):
        old,new,gate=self._verify_predecessor_authority(grant)
        target=PLAN["REVISION_ROOT"]/self.p["source"]
        secure_revision_directory(target)
        self.retain(target/"gateway.py",gate,0o644)
        self.require_runtime_candidate_read(target/"gateway.py",grant)
        self.retain(self._backup(grant.old),old,0o600)
        self.retain(self._backup(grant.target),new,0o600)
        self._deadline=grant.deadline

    def set_clock(self,wall,mono): self._wall,self._mono=wall,mono


def main():
    try:
        if os.geteuid()!=0 or len(sys.argv) not in (3,5) or sys.argv[1] not in ("apply","recover"):
            raise ValueError("Exact protected Manager rollout invocation required")
        pins=PLAN["pins"](read(Path(sys.argv[2]),modes=(0o600,),limit=4096))
        host=Host(pins)
        if sys.argv[1]=="recover":
            if len(sys.argv)!=3:
                raise ValueError("Recovery takes no new release or authorization")
            with host.test_activation_lock():
                pending=host.marker()
                if not pending:
                    raise ValueError("No interrupted TEST activation to recover")
                outcome=STATE["restore"](host,pending)
        else:
            if len(sys.argv)!=5:
                raise ValueError("Expected exact pin, signed release and operator grant")
            raw=PLAN["AUTH"]["json_bytes"](read(Path(sys.argv[4]),modes=(0o600,),limit=4096))
            wall,mono=time.time(),time.monotonic()
            grant=AUTH["admission"](raw,pins,wall_now=wall,monotonic_now=mono,grant_type=STATE["Grant"])
            host.attach_release(sys.argv[3],raw,handoff=PLAN["verified_handoff_args"]())
            host.set_clock(wall,mono)
            host.bootstrap_state_if_absent(grant)
            outcome=STATE["activate"](host,grant)
        print(json.dumps({"stage":"test","activation":outcome},sort_keys=True))
        return 0
    except (ValueError,OSError,TypeError,KeyError,RuntimeError,subprocess.SubprocessError):
        print(json.dumps({"stage":"test","activation":"blocked_review_exact_host_state"}),file=sys.stderr)
        return 2


if __name__=="__main__": raise SystemExit(main())

from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parent
P=runpy.run_path(str(ROOT/"vpc-return-policy.py"))
V=runpy.run_path(str(ROOT/"verify-vpc-rollout.py"))
S=("test","prod")


class PolicyTests(unittest.TestCase):
    @staticmethod
    def hint():
        return dict(egress=dict(vless_outbound={"protocol":"vless"}),
                    test_lane={},prod_lane={},native_gate={"uid":1002,"gid":1003})

    def test_prospective_config_is_separate_exact_and_idempotent(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d).resolve()
            src=root/"integrated.json"
            out=root/"proposed.json"
            current=self.hint()
            src.write_text(json.dumps(current))
            prepare=P["prepare_config"]
            with patch.dict(prepare.__globals__,{"private_file":lambda p:p}):
                digest=prepare(src,out)
                self.assertEqual(digest,prepare(src,out))
                self.assertEqual(digest,hashlib.sha256(out.read_bytes()).hexdigest())
                self.assertEqual(json.loads(src.read_text()),current)
                self.assertEqual(json.loads(out.read_text())["egress"]["gateway_return_cidrs"],[P["YNDX"]])
                with self.assertRaises(ValueError):
                    prepare(src,src)
                current["egress"]["gateway_return_cidrs"]=["198.19.35.132/32"]
                src.write_text(json.dumps(current))
                with self.assertRaises(ValueError):
                    prepare(src,out)

    def plan(self, root):
        project="fixture-yandex"
        cfg=root/"new.json"
        orig=root/"original.json"
        old=self.hint()
        old.pop("native_gate")
        proposed=self.hint()
        proposed["egress"]["gateway_return_cidrs"]=[P["YNDX"]]
        proposed["test_lane"]["hosted_sites_ingress"]=False
        orig.write_text(json.dumps(old))
        cfg.write_text(json.dumps(proposed))
        def mount(src,target):
            return dict(type="bind",source=str(src),target=target,read_only=True,bind={"create_host_path":False})
        m=[mount(orig,"/run/craft-manager.json"),
           dict(type="volume",source="engine-data",target="/var/lib/docker",volume={}),
           dict(type="volume",source="manager-data",target="/var/lib/craft-manager",volume={})]
        for stage in S:
            home=root/f"runtime-{stage}"
            dst=f"/run/craft-runtime/{stage}"
            for x in ("base/settings.json","base/codex","ingress-tls"):
                m.append(mount(home/x,dst+"/"+x))
        data=dict(name=project,networks={"default":{"name":project+"_default","ipam":{}}},volumes={
                x:{"name":project+"_"+x} for x in ("engine-data","manager-data")},services={
                 "manager":dict(image=P["LEGACY"],platform="linux/amd64",privileged=True,pull_policy="never",init=True,
                  command=None,entrypoint=None,tmpfs=["/run/craft-engine"],restart="unless-stopped",
                  healthcheck=dict(test=["CMD","/usr/local/bin/craft-manager","health"],
                                   interval="10s",timeout="5s",retries=12),
                  volumes=m,networks={"default":None},environment={"CRAFT_MANAGER_PROD_OPT_IN":"1"},
                  ports=[dict(target=x,published=str(x),protocol="tcp",host_ip="10.1.0.1",mode="ingress") for x in (8443,8444)])})
        f=root/"rollback.json"
        f.write_text(json.dumps(data))
        return cfg,orig,f,data

    def test_legacy_plan_rejects_mutated_config_and_public_bind(self):
        with tempfile.TemporaryDirectory() as d:
            cfg,orig,f,data=self.plan(Path(d).resolve())
            require_plan=P["require_plan"]
            def digest():
                return hashlib.sha256(f.read_bytes()).hexdigest()
            with patch.dict(require_plan.__globals__,{"private_file":lambda p:p}):
                self.assertEqual(require_plan(cfg,f,digest())[0],"fixture-yandex")
                with self.assertRaises(ValueError):
                    require_plan(cfg,f,"0"*64)
                proposed=json.loads(cfg.read_text())
                cfg.write_text(json.dumps({**proposed,"unrelated_setting":True}))
                with self.assertRaisesRegex(ValueError,"unrelated"):
                    require_plan(cfg,f,digest())
                cfg.write_text(json.dumps(proposed))
                data["services"]["manager"]["post_start"]=[{"command":["unexpected"]}]
                f.write_text(json.dumps(data))
                with self.assertRaisesRegex(ValueError,"immutable legacy Manager"):
                    require_plan(cfg,f,digest())
                del data["services"]["manager"]["post_start"]
                data["volumes"]["engine-data"]["driver_opts"]={"device":"/unexpected"}
                f.write_text(json.dumps(data))
                with self.assertRaisesRegex(ValueError,"persistent volume"):
                    require_plan(cfg,f,digest())
                del data["volumes"]["engine-data"]["driver_opts"]
                data["services"]["manager"]["ports"][0]["host_ip"]="0.0.0.0"
                f.write_text(json.dumps(data))
                with self.assertRaisesRegex(ValueError,"listeners"):
                    require_plan(cfg,f,digest())

    def test_rollback_accepts_only_semantically_identical_sites_binding_migration(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d).resolve()
            cfg,orig,f,data=self.plan(root)
            require_plan=P["require_plan"]
            old=json.loads(orig.read_text())
            prospective=json.loads(cfg.read_text())
            test=dict(hosted_sites_ingress=False, base_browser_upstream="http://base-test:8891")
            prod=dict(host_bind_ip="10.2.3.4", base_browser_upstream="http://base-prod:8891", https_hostname="prod.fixture.invalid")
            old.update(test_lane=test, prod_lane=prod)
            orig.write_text(json.dumps(old))
            bind={"upstream":prod["base_browser_upstream"], "auth_ref":"base/settings.json#hosted_sites"}
            prospective.update(ingress_schema=2, test_lane=dict(base_browser_upstream=test["base_browser_upstream"], sites_binding=None),
                               prod_lane={**prod, "sites_binding":bind})
            cfg.write_text(json.dumps(prospective))
            tls=root/"runtime-prod/ingress-tls"
            tls.mkdir(parents=True)
            for name, text in (("gateway-only","1\n"),("gateway-key","a"*64+"\n"),
                               ("gateway-origin-host","private.prod.fixture.invalid\n")):
                path=tls/name
                path.write_text(text)
                path.chmod(0o600)
            settings=root/"runtime-prod/base/settings.json"
            settings.parent.mkdir()
            settings.write_text(json.dumps({"stage":"prod", "state_directory":"/state", "public_origin":"https://prod.fixture.invalid",
                                            "hosted_sites":{"read_token":"a"*64,"effects_token":"b"*64}}))
            settings.chmod(0o600)
            digest=hashlib.sha256(f.read_bytes()).hexdigest()
            with patch.dict(require_plan.__globals__,{"private_file":lambda p:p}):
                self.assertEqual(require_plan(cfg,f,digest)[0],"fixture-yandex")
                for lane, value in (("test_lane", {"upstream":test["base_browser_upstream"], "auth_ref":bind["auth_ref"]}),
                                    ("prod_lane", None), ("prod_lane",{**bind,"upstream":"http://base-test:8891"}),
                                    ("prod_lane",{**bind,"auth_ref":"wrong"})):
                    bad={**prospective, lane:{**prospective[lane], "sites_binding":value}}
                    cfg.write_text(json.dumps(bad))
                    with self.assertRaisesRegex(ValueError,"effective protected ingress"):
                        require_plan(cfg,f,digest)
                cfg.write_text(json.dumps(prospective))
                settings.write_text("{}")
                with self.assertRaisesRegex(ValueError,"effective protected ingress"):
                    require_plan(cfg,f,digest)

    def test_stale_ports_or_closed_file_fail_before_window(self):
        with tempfile.TemporaryDirectory() as d:
            cfg,orig,plan,obj=self.plan(Path(d).resolve())
            project=obj["name"]; svc=obj["services"]["manager"]
            live=dict(Image=P["LEGACY_ID"],Config=dict(Image=P["LEGACY"]),
                      HostConfig=dict(NetworkMode=project+"_default",Privileged=True,PortBindings={
                         str(p["target"])+"/tcp":[dict(HostIp=p["host_ip"],HostPort=p["published"])] for p in svc["ports"]}),
                      Mounts=[dict(Destination=x["target"],Type=x["type"],RW=not x.get("read_only",False),
                                   Name=project+"_"+x["source"],Source=x["source"]) for x in svc["volumes"]])
            compare=P["compare_live_legacy"]
            compare(project,svc,live)
            live["HostConfig"]["PortBindings"]["8443/tcp"][0]["HostIp"]="10.1.0.2"
            with self.assertRaisesRegex(ValueError,"listener bindings"):
                compare(project,svc,live)
            live["HostConfig"]["PortBindings"]["8443/tcp"][0]["HostIp"]="10.1.0.1"
            bind=next(m for m in live["Mounts"] if m["Destination"]=="/run/craft-manager.json")
            bind["Source"]=str(cfg)
            with self.assertRaisesRegex(ValueError,"config or legacy bind"):
                compare(project,svc,live)

    def test_qualification_error_labels_are_static_and_hide_output(self):
        cmd=V["command"]
        sample="PRIVATE-FIXTURE-STRING"
        with patch.object(subprocess,"run",return_value=subprocess.CompletedProcess(["curl"],28,sample,sample)):
            with self.assertRaises(cmd.__globals__["Failure"]) as e:
                cmd("public.prod.visual","curl")
            self.assertEqual((e.exception.step,e.exception.reason),("public.prod.visual","subprocess exit=28"))
        with patch.object(subprocess,"run",side_effect=subprocess.TimeoutExpired(["cmd",sample],2)):
            with self.assertRaises(cmd.__globals__["Failure"]) as e:
                cmd("native.test.initialize-and-deny","exec")
            self.assertEqual((e.exception.step,e.exception.reason),("native.test.initialize-and-deny","deadline"))


    def test_runner_identifies_public_transport_failure_without_masking_native_success(self):
        q=V["run_qualification"]
        fail=q.__globals__["Failure"]
        spec={stage+"_lane":{"https_hostname":stage+".example.invalid"} for stage in S}
        def wire(step,*_args,**_kwargs):
            if step=="public.test.visual":
                raise fail(step,"subprocess exit=28")
            if step.startswith("native."):
                return ""
            return "401" if step.endswith(".graph") else "200"
        out,err=io.StringIO(),io.StringIO()
        with tempfile.TemporaryDirectory() as d:
            witness=Path(d)/"snapshot.json"
            with patch.dict(q.__globals__,{"witness":lambda *x:(spec,(),(),{}),"command":wire}):
                with redirect_stdout(out),redirect_stderr(err),self.assertRaises(fail):
                    q(Path(d)/"config.json","legacy","fixture-yandex",witness,True)
            self.assertFalse(witness.exists())
        self.assertIn("PASS native.test.initialize-and-deny (no model turn)",out.getvalue())
        self.assertIn("PASS native.prod.initialize-and-deny (no model turn)",out.getvalue())
        self.assertIn("PASS ingress.test.visual HTTP 200",out.getvalue())
        self.assertEqual(err.getvalue().strip(),"FAIL public.test.visual: subprocess exit=28")


if __name__=="__main__":
    unittest.main()

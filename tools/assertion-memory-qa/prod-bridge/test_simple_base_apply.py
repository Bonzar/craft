"""Exercise the normal post-admission Base receiver through A, B and A again."""
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import sys
import tarfile
import tempfile
import time
import threading
import unittest
from unittest.mock import patch

import base_payload as receiver


@lru_cache(maxsize=None)
def artifact(name, revision, *, native=True):
    members={'BASE_RELEASE_TAG':b'assertion-memory-v9.0.0\n','REVISION':(revision+'\n').encode(),'QA_PROFILE':b'assertion-memory-synthetic-qa-v1\n',
             'prototypes/assertion_memory/http_server.py':b'# synthetic Base\n',
             'prototypes/assertion_memory/browser_api/app.py':b'<title>fixture</title>','prototypes/assertion_memory/requirements-browser-api.txt':b'fixture',
             'version':name.encode(),'only-'+name:name.encode()}
    if native:
        members['BASE_BROWSER_LISTENER_CONTRACT']=b'assertion-memory-base-browser-listener-v1\n'
    members['SHA256SUMS']=''.join(sha256(data).hexdigest()+'  '+path+'\n' for path,data in members.items()).encode()
    buffer=BytesIO()
    with tarfile.open(fileobj=buffer,mode='w:gz') as archive:
        for path,data in members.items():
            info=tarfile.TarInfo(path)
            info.size=len(data)
            archive.addfile(info,BytesIO(data))
    return buffer.getvalue()


def fixture_prepare(action, release):
    assert action=='prepare'
    bindir=release/'venv'/'bin'
    bindir.mkdir(parents=True)
    (bindir/'python').symlink_to(sys.executable)


class ReplaceBase(unittest.TestCase):
    def test_existing_test_handoff_prepared_before_stop_and_single_launch(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            config=root/'control'/'test'
            config.mkdir(parents=True)
            (root/'releases').mkdir()
            (root/'deploy.lock').touch()
            (root/'state').mkdir()
            sentinels=[root/'state'/n for n in ('fictional.sqlite3','mcp-token','prod.sqlite3')]
            for f in sentinels: f.write_text(f.name)
            before=[(f.stat().st_ino,f.read_bytes()) for f in sentinels]
            order=[]
            occupied = 'fixture listener'
            def receive(letter,hook):
                revision=letter*40
                payload=artifact(letter,revision)
                return receiver.deploy(BytesIO(payload),revision,sha256(payload).hexdigest(),
                    root=root,config=config,hook=hook)
            with patch.object(receiver,'simple_launcher',return_value=None), \
                 patch.object(receiver,'handoff_existing_test') as handoff:
                receive('a',lambda action,target: fixture_prepare(action,target)
                    if action=='prepare' else None)
                handoff.assert_not_called()
            previous=(root/'current').resolve(strict=True)
            command=[*receiver.USER_CONTROL,'restart',receiver.TEST_PORTABLE]
            split={receiver.TEST_GRAPH:'101',receiver.TEST_MCP:'102'}
            def state(argv,**kw):
                if argv[0]=='/usr/bin/ss':
                    self.assertEqual(argv[-1], '( sport = :8891 or sport = :8893 )')
                    return occupied
                pid=split.get(argv[-1],'0')
                return 'LoadState=loaded\nActiveState='+('active' if int(pid) else 'inactive')+'\nMainPID='+pid
            def effect(argv,**kw):
                if argv[2]=='stop':
                    self.assertEqual(argv,[*receiver.USER_CONTROL,'stop',receiver.TEST_GRAPH,receiver.TEST_MCP])
                    self.assertEqual((root/'current').resolve(),previous)
                    self.assertTrue(any((p/'version').read_text()=='b' and (p/'venv/bin/python').is_file()
                        for p in (root/'releases').iterdir() if (p/'version').is_file()))
                    split.update({name:'0' for name in split})
                    order.append('stop')
                else:
                    self.assertEqual(argv,command)
                    self.assertEqual((root/'current').resolve(),kw['cwd'])
                    self.assertEqual((kw['cwd']/'version').read_text(),'b')
                    order.append('start')
            lstat=Path.lstat
            resolve=Path.resolve
            marker=config/'portable-base-commissioned-v1.json'
            marker.touch()
            def observed_stat(path):
                if path==marker:
                    raw=list(lstat(path))
                    raw[4]=0  # only the trusted commissioning marker owner is synthetic
                    return os.stat_result(raw)
                return lstat(path)
            def observed_cwd(path,*args,**kw):
                if str(path) in ('/proc/101/cwd','/proc/102/cwd'): return previous
                return resolve(path,*args,**kw)
            with patch.object(receiver,'BASE_CONTROL',config.parent), \
                 patch.object(receiver,'TEST_RELEASE_ROOT',root), \
                 patch.object(receiver,'simple_launcher',return_value=command), \
                 patch.object(receiver.subprocess,'check_output',side_effect=state), \
                 patch.object(receiver.subprocess,'run',side_effect=effect), \
                 patch.object(Path,'lstat',observed_stat),patch.object(Path,'resolve',observed_cwd):
                with self.assertRaisesRegex(ValueError,'port is still occupied'):
                    receive('b',fixture_prepare)
                self.assertEqual(order,['stop'])
                self.assertEqual((root/'current').resolve(),previous)
                split.update({receiver.TEST_GRAPH:'101',receiver.TEST_MCP:'102'})
                occupied=''
                order.clear()
                receive('b',fixture_prepare)
            self.assertEqual(order,['stop','start'])
            self.assertEqual([(f.stat().st_ino,f.read_bytes()) for f in sentinels],before)

    def test_receiver_replaces_only_app_while_running_a_b_a(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder).resolve()
            state=root/'state'
            config=root/'config'
            state.mkdir()
            config.mkdir()
            (root/'releases').mkdir()
            (root/'deploy.lock').touch(mode=0o600)
            data=state/'memory.sqlite3'
            data.write_bytes(b'fictional retained state')
            launches=state/'launches'
            setting=config/'simple-base-launch.json'
            setting.write_text(json.dumps({'supervisor':[sys.executable,'-c',
                'import pathlib,sys; pathlib.Path(sys.argv[1]).open("a").write('
                'pathlib.Path("version").read_text()+"\\n")',str(launches)]}))
            prior=setting.read_bytes()
            releases={name:(i*40,artifact(name,i*40)) for name,i in (('A','a'),('B','b'))}
            for name in ('A','B','A'):
                revision,payload=releases[name]
                command=json.loads(prior)['supervisor']
                # Only the trusted UID=0 config selection is mocked for
                # unprivileged CI. Real receiver, unpack, policy and launch run.
                with patch.object(receiver,'simple_launcher',return_value=command) as trusted:
                    result=receiver.deploy(BytesIO(payload),revision,sha256(payload).hexdigest(),
                                           root=root,config=config,hook=fixture_prepare)
                self.assertEqual(trusted.call_args_list,[unittest.mock.call(config)]*2)
                self.assertEqual(result,revision+'-'+sha256(payload).hexdigest())
                active=(root/'current').resolve(strict=True)
                self.assertEqual(active,root/'releases'/result)
                self.assertIn(active,(root/'releases').iterdir())
                self.assertTrue((active/('only-'+name)).is_file())
                self.assertFalse((active/('only-'+('B' if name=='A' else 'A'))).exists())
                self.assertEqual(data.read_bytes(),b'fictional retained state')
                self.assertEqual(setting.read_bytes(),prior)
            self.assertEqual(launches.read_text(),'A\nB\nA\n')

            revision,payload=releases['A']
            digest=sha256(payload).hexdigest()
            pointer=root/'current'
            inode=pointer.lstat().st_ino
            with patch.object(receiver,'simple_launcher',return_value=command), \
                 patch.object(receiver,'swap',wraps=receiver.swap) as swap:
                receiver.deploy(BytesIO(payload),revision,digest,
                                root=root,config=config,hook=fixture_prepare)
                swap.assert_not_called()
            self.assertEqual(pointer.lstat().st_ino,inode)
            self.assertEqual(launches.read_text(),'A\nB\nA\nA\n')

            # Unsupported archives must not prepare, switch or start.
            revision='c'*40
            unsupported=artifact('C',revision,native=False)
            with patch.object(receiver,'simple_launcher',return_value=command), \
                 patch.object(receiver,'swap',wraps=receiver.swap) as swap, \
                 patch.object(receiver,'prepare',wraps=receiver.prepare) as prepare:
                with self.assertRaisesRegex(ValueError,'native_base_artifact_required'):
                    receiver.deploy(BytesIO(unsupported),revision,sha256(unsupported).hexdigest(),
                                    root=root,config=config,hook=fixture_prepare)
                swap.assert_not_called()
                prepare.assert_not_called()
            self.assertEqual(pointer.lstat().st_ino,inode)
            self.assertEqual(launches.read_text(),'A\nB\nA\nA\n')

            # A stray data file is not an application artifact; refuse before
            # changing either directory or launching anything.
            protected=(root/'current').resolve(strict=True)/'stray.sqlite3'
            protected.write_bytes(b'outside the app manifest')
            revision,payload=releases['B']
            with patch.object(receiver,'simple_launcher',return_value=command):
                with self.assertRaisesRegex(ValueError,'retained_release_changed'):
                    receiver.deploy(BytesIO(payload),revision,sha256(payload).hexdigest(),
                                    root=root,config=config,hook=fixture_prepare)
            self.assertEqual(protected.read_bytes(),b'outside the app manifest')
            self.assertEqual(launches.read_text(),'A\nB\nA\nA\n')


    def test_failed_prepare_can_retry_without_touching_current_or_state(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            (root/'releases').mkdir()
            (root/'deploy.lock').touch()
            config=root/'control.json'
            state=root/'memory.sqlite3'
            config.write_text('fixed')
            state.write_text('fictional')
            argv=[sys.executable,'-B','-c','pass']
            def release(label, hook, command=argv):
                rev=label.lower()*40
                body=artifact(label,rev)
                with patch.object(receiver,'simple_launcher',return_value=command):
                    return receiver.deploy(BytesIO(body),rev,sha256(body).hexdigest(),
                                           root=root,config=root,hook=hook)
            release('A',fixture_prepare)
            a=(root/'current').resolve()
            def failed_prepare(action,target):
                fixture_prepare(action,target)
                raise RuntimeError('prepare refused')
            with self.assertRaisesRegex(RuntimeError,'prepare refused'):
                release('B',failed_prepare)
            self.assertEqual((root/'current').resolve(),a)
            self.assertTrue((a/'venv/bin/python').is_file())
            from subprocess import CalledProcessError, TimeoutExpired
            with self.assertRaises(CalledProcessError):
                release('B',fixture_prepare,[sys.executable,'-c','raise SystemExit(9)'])
            self.assertTrue((a/'venv/bin/python').is_file())
            self.assertNotEqual((root/'current').resolve(),a)
            release('A',fixture_prepare)
            with patch.object(receiver.subprocess,'run',side_effect=TimeoutExpired(argv,30)):
                with self.assertRaises(TimeoutExpired):
                    release('B',fixture_prepare)
            self.assertTrue((a/'venv/bin/python').is_file())
            release('A',fixture_prepare)
            release('B',fixture_prepare)  # successful handoff receipt only
            self.assertTrue((a/'venv/bin/python').is_file())
            self.assertEqual(config.read_text(),'fixed')
            self.assertEqual(state.read_text(),'fictional')


    def test_conflicting_modes_refuse_under_lane_lock_without_side_effects(self):
        import fcntl
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            (root/'releases').mkdir()
            (root/'deploy.lock').touch()
            state=root/'state.sqlite3'
            state.write_bytes(b'unchanged')
            data=artifact('E','e'*40)
            argv=[sys.executable,'-c','raise AssertionError("not launched")']
            marker=root/'base-test.enabled'
            marker.symlink_to(root/'missing-retention-marker')  # present, not valid
            def invoke(sequence, conflict=True):
                def lookup():
                    with (root/'deploy.lock').open('rb') as f:
                        with self.assertRaises(BlockingIOError):
                            fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
                    return next(sequence)
                first=next(sequence)
                values=iter((first,))
                def selector(config):
                    try: return next(values)
                    except StopIteration: return lookup()
                config=receiver.release_retention
                scoped=dict(config.SCOPES)
                scoped['base-test']=(root,0)
                with patch.object(config,'SCOPES',scoped),patch.object(config,'CONFIG',root), \
                     patch.object(receiver,'simple_launcher',side_effect=selector), \
                     patch.object(receiver,'prepare',wraps=receiver.prepare) as prepare:
                    if conflict:
                        with self.assertRaisesRegex(ValueError,'base_release_mode_conflict'):
                            receiver.deploy(BytesIO(data),'e'*40,sha256(data).hexdigest(),root=root,
                                            config=root,hook=fixture_prepare)
                        prepare.assert_not_called()
                    else:
                        receiver.deploy(BytesIO(data),'e'*40,sha256(data).hexdigest(),root=root,
                                        config=root,hook=lambda action,path: fixture_prepare(action,path)
                                        if action=='prepare' else None)
            invoke(iter([argv,argv]))   # simple dispatch
            invoke(iter([None,argv]))  # normal dispatch selected just before competing config
            self.assertFalse((root/'current').exists())
            self.assertEqual(list((root/'releases').iterdir()),[])
            self.assertEqual(state.read_bytes(),b'unchanged')
            self.assertTrue(marker.is_symlink())
            marker.unlink()
            invoke(iter([None,None]),conflict=False)
            self.assertEqual(((root/'current').resolve()/'version').read_text(),'E')
            self.assertEqual(state.read_bytes(),b'unchanged')
            marker.write_bytes(b'on\n')
            real_retention_calls=[]
            class Policy:
                stores=[object()]
                def preflight(self): real_retention_calls.append('preflight')
                def sweep(self, phase): real_retention_calls.append(phase)
            with patch.object(receiver,'bindings',return_value=lambda fd:Policy()):
                invoke(iter([None,None]),conflict=False)
            self.assertEqual(real_retention_calls,['preflight','after_commit'])

    def test_supervisor_ack_releases_lock_while_runtime_is_still_running(self):
        import fcntl
        import subprocess
        import textwrap

        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder).resolve()
            (root/'releases').mkdir()
            (root/'deploy.lock').touch(mode=0o600)
            request=root/'request'
            ack=root/'ack'
            runner=root/'enqueue.py'
            runner.write_text(textwrap.dedent("""
                import os,pathlib,sys,time
                assert os.environ['PYTHONDONTWRITEBYTECODE']=='1'
                request,ack=map(pathlib.Path,sys.argv[1:])
                request.write_text(str(pathlib.Path.cwd()))
                for _ in range(100):
                    if ack.is_file():break
                    time.sleep(.02)
                assert ack.is_file()
                ack.unlink()
                """))
            command=[sys.executable,str(runner),str(request),str(ack)]
            ready=root/'active'
            children=[]
            errors=[]
            def supervisor():
                try:
                    for _ in range(2):
                        for _ in range(200):
                            if request.is_file() and request.stat().st_size>0:break
                            time.sleep(.02)
                        app=Path(request.read_text())
                        request.unlink()
                        if children:
                            children[-1].terminate()
                            children[-1].wait(timeout=3)
                        ready.unlink(missing_ok=True)
                        code=("import sys,time,pathlib; "
                              "import prototypes.assertion_memory.http_server; "
                              "pathlib.Path(sys.argv[1]).write_text(pathlib.Path('version').read_text()); "
                              "time.sleep(15)")
                        child=subprocess.Popen([sys.executable,'-B','-c',code,str(ready)],cwd=app)
                        children.append(child)
                        for _ in range(100):
                            if ready.is_file() and ready.stat().st_size>0:break
                            if child.poll() is not None:raise RuntimeError('fixture service exited')
                            time.sleep(.02)
                        assert ready.is_file()
                        ack.touch()
                except Exception as exc:
                    errors.append(exc)
            server=threading.Thread(target=supervisor,daemon=True)
            server.start()
            try:
                for letter,revision in [('A','a'*40),('B','b'*40)]:
                    archive=artifact(letter,revision)
                    with patch.object(receiver,'simple_launcher',return_value=command):
                        receiver.deploy(BytesIO(archive),revision,sha256(archive).hexdigest(),
                                        root=root,config=root,hook=fixture_prepare)
                    self.assertEqual(ready.read_text(),letter)
                    self.assertIsNone(children[-1].poll())
                    with (root/'deploy.lock').open('rb') as f:
                        fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
                    active=(root/'current').resolve(strict=True)
                    self.assertEqual(list(active.rglob('__pycache__')),[])
                server.join(timeout=5)
                self.assertFalse(server.is_alive())
                self.assertEqual(errors,[])
            finally:
                for process in children:
                    if process.poll() is None:
                        process.terminate()
                        process.wait(timeout=3)


class PairedCanonicalSelector(unittest.TestCase):
    def test_atomic_manifest_enables_both_or_refuses_both(self):
        with tempfile.TemporaryDirectory() as temp:
            control=Path(temp)
            test=control/'test'; test.mkdir()
            prod=control/'production'; prod.mkdir()
            shared=control/'simple-base-launch-pair-v1.json'
            proposed=control/'candidate.json'
            real_stat,real_fstat=Path.lstat,os.fstat

            def fixture_root(st):
                fields=list(st); fields[4]=0
                return os.stat_result(fields)

            def fstat(fd):
                meta=real_fstat(fd)
                return fixture_root(meta) if os.readlink('/proc/self/fd/'+str(fd))==str(shared) else meta

            def lstat(path):
                meta=real_stat(path)
                return fixture_root(meta) if path in (shared,control) else meta

            def publish(value):
                proposed.write_text(value)
                os.replace(proposed,shared)

            def both_refuse(pattern):
                for lane in (test,prod):
                    with self.assertRaisesRegex(ValueError,pattern):
                        receiver.simple_launcher(lane)

            with patch.object(receiver,'BASE_CONTROL',control), patch.object(os,'fstat',fstat), \
                 patch.object(Path,'lstat',lstat), patch.object(receiver,'base_current_only_present',return_value=False) as retention:
                self.assertEqual([receiver.simple_launcher(lane) for lane in (test,prod)],[None,None])
                publish('null')
                both_refuse('invalid paired Base')
                publish('{"test":["/test-base"],"test":["/different"],"prod":["/prod-base"]}')
                both_refuse('duplicate Base')
                publish('{"test":["/test-base"]}')
                both_refuse('invalid paired Base')
                publish('{"test":["/test-base"],"prod":["not-absolute"]}')
                both_refuse('invalid managed Base')
                for malformed in (['/prod-base', 'arg'+chr(0)+'suffix'],
                                  ['/prod'+chr(0)+'-base'],
                                  ['/prod-base', chr(0xd800)]):
                    publish(json.dumps({'test':['/test-base'],'prod':malformed}))
                    both_refuse('invalid managed Base')
                    with patch.object(receiver,'prepare') as prepare, patch.object(receiver,'swap') as swap,                          patch.object(receiver.subprocess,'run') as run:
                        for lane in (test,prod):
                            with self.assertRaisesRegex(ValueError,'invalid managed Base'):
                                receiver.deploy(BytesIO(b''),'a'*40,'b'*64,root=lane,config=lane)
                        prepare.assert_not_called()
                        swap.assert_not_called()
                        run.assert_not_called()
                publish(json.dumps({'test':['/test-base'],'prod':['/prod-base','кириллица']}))
                self.assertEqual([receiver.simple_launcher(lane) for lane in (test,prod)],
                                 [['/test-base'],['/prod-base','кириллица']])
                retention.side_effect=lambda r:r==receiver.release_retention.SCOPES['base-prod'][0]
                both_refuse('base_release_mode_conflict')
                retention.side_effect=None
                (test/'simple-base-launch.json').symlink_to(control/'missing')
                both_refuse('base_release_unpaired_selector')
                (test/'simple-base-launch.json').unlink()
                shared.unlink()
                self.assertEqual([receiver.simple_launcher(lane) for lane in (test,prod)],[None,None])

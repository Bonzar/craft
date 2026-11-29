"""Exercise the normal post-admission Base receiver through A, B and A again."""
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


def artifact(name, revision):
    members={'BASE_RELEASE_TAG':b'assertion-memory-v9.0.0\n','REVISION':(revision+'\n').encode(),'QA_PROFILE':b'assertion-memory-synthetic-qa-v1\n',
             'prototypes/assertion_memory/http_server.py':b'# synthetic Base\n',
             'apps/graph_viewer/web/dist/index.html':b'<title>fixture</title>',
             'version':name.encode(),'only-'+name:name.encode()}
    members['SHA256SUMS']=''.join(sha256(data).hexdigest()+'  '+path+'\n' for path,data in members.items()).encode()
    buffer=BytesIO()
    with tarfile.open(fileobj=buffer,mode='w:gz') as archive:
        for path,data in members.items():
            info=tarfile.TarInfo(path)
            info.size=len(data)
            archive.addfile(info,BytesIO(data))
    return buffer.getvalue()


class ReplaceBase(unittest.TestCase):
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
                                           root=root,config=config)
                trusted.assert_called_once_with(config)
                self.assertEqual(result,revision+'-'+sha256(payload).hexdigest())
                active=(root/'current').resolve(strict=True)
                self.assertEqual(active,root/'releases'/result)
                self.assertEqual(list((root/'releases').iterdir()),[active])
                self.assertTrue((active/('only-'+name)).is_file())
                self.assertFalse((active/('only-'+('B' if name=='A' else 'A'))).exists())
                self.assertEqual(data.read_bytes(),b'fictional retained state')
                self.assertEqual(setting.read_bytes(),prior)
            self.assertEqual(launches.read_text(),'A\nB\nA\n')

            # A stray data file is not an application artifact; refuse before
            # changing either directory or launching anything.
            protected=(root/'current').resolve(strict=True)/'stray.sqlite3'
            protected.write_bytes(b'outside the app manifest')
            revision,payload=releases['B']
            with patch.object(receiver,'simple_launcher',return_value=command):
                with self.assertRaisesRegex(ValueError,'retained_release_changed'):
                    receiver.deploy(BytesIO(payload),revision,sha256(payload).hexdigest(),
                                    root=root,config=config)
            self.assertEqual(protected.read_bytes(),b'outside the app manifest')
            self.assertEqual(launches.read_text(),'A\nB\nA\n')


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
                                        root=root,config=root)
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

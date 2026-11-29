"""Real signed wire and release transaction; fake machine control only."""
from io import BytesIO
from pathlib import Path
import subprocess
import tarfile
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

import runtime_companion as companion
import runtime_host as host
import runtime_receive as wire
import sequential_fresh_unit as fresh


class FreshReceive(TestCase):
    def test_signed_receiver_first_activation_and_retry_use_existing_release(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            policy=root/'policy'
            policy.mkdir()
            (policy/'sequential-fresh-v1').write_bytes(b'on\n')
            visual=root/'test'
            for p in (visual/'releases',visual/'runtime'/'versions'):
                p.mkdir(parents=True)
            (visual/'deploy.lock').touch(mode=0o600)
            assets={'index.html':b'<html/>','assets/index-fixture.js':b'// js',
                    'assets/index-fixture.css':b'/* css */','assets/graph.worker-fixture.js':b'// worker'}
            manifest=companion.wire({name:companion.digest(v) for name,v in assets.items()})
            archive=BytesIO()
            with tarfile.open(fileobj=archive,mode='w') as tar:
                for name,value in {**assets,'manifest.json':manifest}.items():
                    member=tarfile.TarInfo(name)
                    member.size=len(value)
                    tar.addfile(member,BytesIO(value))
            static=archive.getvalue()
            expected=companion.identity('assertion-memory-visual-v0.1.5','a'*40,'123','456',
                                        companion.digest(static))
            runtime=companion.build(expected,{name:b'fixture' for name in companion.RUNTIME_FILES},
                                    packed=True)
            key=root/'key'
            subprocess.run(['/usr/bin/ssh-keygen','-q','-t','ed25519','-N','','-f',str(key)],check=True)
            (policy/'allowed-signers').write_text('visual-test '+key.with_suffix('.pub').read_text())
            signature=companion.sign(expected,companion.digest(runtime),key.read_text(),stage='test')
            stmt,body=wire.assemble(expected,runtime,signature,static,stage='test')
            payload=body.getvalue()
            # Real receiver exercises admission, pointer transaction and restart selection.
            # Synthetic host substitutes site-independent readiness and process control.
            with mock.patch.dict(host.HOST_SCOPE,{'test':(policy,visual,8829,'fixed.py')}), \
                 mock.patch.object(fresh,'ROOT',root), mock.patch.object(host,'_root_owned',return_value=True), \
                 mock.patch.object(host,'load_commissioning',return_value=fresh), \
                 mock.patch.object(host,'enabled',return_value=True), \
                 mock.patch.object(host,'health_credential',return_value='fixture-key'), \
                 mock.patch.object(host,'restart') as restart, mock.patch.object(host,'smoke') as smoke:
                with self.assertRaises(ValueError):
                    host.receive('test',stmt,BytesIO(payload+b'!'))
                self.assertFalse(restart.called)
                for _ in range(2):
                    reply=host.receive('test',stmt,BytesIO(payload))
                    self.assertEqual(reply['runtime_sha256'],companion.digest(runtime))
                self.assertEqual(restart.call_count,1)
                self.assertEqual(smoke.call_count,2)
                self.assertTrue((visual/'current').is_symlink())
                self.assertTrue((visual/'runtime'/'current').is_symlink())

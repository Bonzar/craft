"""Local receiver/bootstrap rehearsal; no host/system bus or real data."""
import fcntl
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase,mock

import base_image_hook as hook
import render_base_image as render
import release_core


class FirstImage(TestCase):
    def test_generated_unit_is_activated_by_stock_transaction_and_failed_start_stops(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            release=root/'releases'/('1'*40+'-'+'2'*64)
            release.mkdir(parents=True)
            (release/'.prepared-v1').write_bytes(b'ok\n')
            spec=dict(uid=hook.os.geteuid(),root=str(root),dependencies='/etc/qa',
                      wheels='/etc/qa/wheels',wheel_lock='/etc/qa/locked.txt',
                      runtime_env='/etc/qa/base.env',browser_port=10089)
            files=render.render(spec)
            self.assertIn('[Service]',files[hook.UNIT])
            self.assertIn(str(root)+'/current',files[hook.UNIT])
            self.assertIn('base_image_hook.py',files['service-hook.sh'])
            lock=root/'deploy.lock'
            changes=[]
            def transaction(_,verb,path):
                # Real core drives durable current and invokes real fixed
                # hook. The test substitutes the user manager and I/O probe.
                if verb=='smoke':
                    raise RuntimeError('synthetic readiness rejected')
                hook.run(spec,verb,str(path))
            with lock.open('xb') as fd:
                lock.chmod(0o600)
                fcntl.flock(fd,fcntl.LOCK_EX)
                with mock.patch.object(hook.subprocess,'run',side_effect=lambda argv,**kw:changes.append(argv)):
                    with self.assertRaisesRegex(RuntimeError,'synthetic readiness'):
                        release_core.activate(root,release,None,transaction)
            self.assertEqual(changes,[[*hook.CONTROL,'restart',hook.UNIT],
                                      [*hook.CONTROL,'stop',hook.UNIT]])
            self.assertFalse((root/'current').exists())
            self.assertFalse((root/release_core.PENDING).exists())

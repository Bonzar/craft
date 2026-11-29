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

    def test_existing_lane_refuses_and_commissioned_lane_can_change_current(self):
        import json
        import os
        with TemporaryDirectory() as tmp:
            d=Path(tmp).resolve()
            root=d/'lane'
            config=d/'policy'
            config.mkdir()
            root.mkdir()
            (root/'releases').mkdir()
            (root/'deploy.lock').touch(mode=0o600)
            env=config/'base.env'
            env.write_bytes(b'synthetic')
            env.chmod(0o640)
            spec=dict(uid=os.getuid(),root=str(root),dependencies=str(config),
                      wheels=str(config/'wheels'),wheel_lock=str(config/'locked.txt'),
                      runtime_env=str(env),browser_port=10089)
            declaration=config/'portable-base-image.json'
            # Only fixture ownership/path checks substitute the root installer.
            with mock.patch.object(render,'render',return_value={
                    'portable-base-image.json':json.dumps(spec,sort_keys=True)+'\n'}), \
                 mock.patch.object(render,'protected'),mock.patch.object(hook,'protected'), \
                 mock.patch.object(hook,'ancestry'),mock.patch.object(render.os,'geteuid',return_value=0):
                declaration.write_text(render.render(spec)['portable-base-image.json'])
                marker=config/'portable-base-commissioned-v1.json'
                current=root/'current'
                current.symlink_to('legacy')
                with self.assertRaisesRegex(ValueError,'existing Base lane'):
                    render.commission(spec)
                self.assertFalse(marker.exists())
                current.unlink()
                env.chmod(0o644)
                with self.assertRaisesRegex(ValueError,'0640'):
                    render.commission(spec)
                env.chmod(0o640)
                render.commission(spec)
                first=root/'releases'/('a'*40+'-'+'b'*64)
                second=root/'releases'/('c'*40+'-'+'d'*64)
                for release in (first,second):
                    release.mkdir()
                    current.unlink(missing_ok=True)
                    current.symlink_to(release)
                    hook.require_binding(spec,declaration)
                with self.assertRaises((FileExistsError,ValueError)):
                    render.commission(spec)
                old=root/'old-lock'
                (root/'deploy.lock').rename(old)
                (root/'deploy.lock').touch(mode=0o600)
                with self.assertRaisesRegex(ValueError,'wrong fresh-image'):
                    hook.require_binding(spec,declaration)

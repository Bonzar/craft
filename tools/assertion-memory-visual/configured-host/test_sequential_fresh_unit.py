from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

import sequential_fresh_unit as config


class EmptyRecovery(TestCase):
    def test_fixed_restart_requires_stopped_service_and_refused_exact_address(self):
        with TemporaryDirectory() as path, mock.patch.object(config,'ROOT',Path(path)):
            root=Path(path)/'test'
            (root/'runtime').mkdir(parents=True)
            seen=[]
            state=['ActiveState=inactive\nMainPID=0\nControlGroup=\nKillMode=control-group\nSendSIGKILL=yes\n']
            inverse=config.bind_empty_inverse('test',fixed_restart=lambda:seen.append('restart'),
                       show=lambda:state[0],refused=lambda port:seen.append(port) or True)
            self.assertTrue(inverse())
            self.assertEqual(seen,['restart',8829])
            state[0]=state[0].replace('MainPID=0','MainPID=41')
            self.assertFalse(inverse())
            self.assertEqual(seen,['restart',8829,'restart'])
            (root/'runtime/current').symlink_to('unverified')
            self.assertFalse(inverse())
            self.assertEqual(seen,['restart',8829,'restart'])

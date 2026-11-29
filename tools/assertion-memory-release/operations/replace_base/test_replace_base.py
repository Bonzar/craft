"""Same executable for an update and an operator-selected previous assembly."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

CLI = Path(__file__).with_name('replace_base.py').resolve()


class ReplaceBase(unittest.TestCase):
    def test_a_to_b_to_a_replaces_only_app_and_launches_each_time(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            instance = root / 'instance'
            instance.mkdir()
            state = instance / 'persistent' / 'memory.sqlite3'
            state.parent.mkdir()
            state.write_bytes(b'fictional retained state')
            config = instance / 'release.json'
            out = instance / 'launch.log'
            config.write_text(json.dumps({'launch': [
                sys.executable, '-c',
                'import pathlib,sys; pathlib.Path(sys.argv[1]).open("a").write('
                'pathlib.Path("version").read_text()+"\\n")',str(out)]}))
            before = config.read_bytes()
            for name in ('A', 'B'):
                artifact = root / name
                artifact.mkdir()
                (artifact / 'version').write_text(name)
                (artifact / ('only-' + name)).write_text(name)
            for name, other in [('A','B'), ('B','A'), ('A','B')]:
                subprocess.run([sys.executable,str(CLI),'--instance',str(instance),
                                '--artifact',str(root/name)],check=True)
                self.assertEqual((instance/'app'/'version').read_text(),name)
                self.assertTrue((instance/'app'/('only-'+name)).is_file())
                self.assertFalse((instance/'app'/('only-'+other)).exists())
                self.assertEqual(state.read_bytes(),b'fictional retained state')
                self.assertEqual(config.read_bytes(),before)
            self.assertEqual(out.read_text(),'A\nB\nA\n')


if __name__ == '__main__':
    unittest.main()

"""Drives the actual fixture launcher with synthetic Docker/system command adapters."""
import os, pathlib, signal, subprocess, sys, tempfile, time, unittest

HERE = pathlib.Path(__file__).parent
SHIM = r'''#!PYTHON
import json, os, pathlib, shutil, signal, subprocess, sys, time
args=sys.argv[1:]; name=pathlib.Path(sys.argv[0]).name
P=pathlib.Path
def touch(n): P(n).touch()
if name=='df': print('9999999999')
elif name=='awk': print('9999999')
elif name=='stat':
 p=P(args[-1]); print(f'{p.stat().st_uid}:{p.stat().st_mode & 0o777:o}')
elif name=='truncate': touch(args[-1])
elif name=='setsid': os.setsid(); os.execvp(args[0],args)
elif name=='timeout':
 budget=float(next(a for a in args if not a.startswith('-')).removesuffix('s'))
 first=next(i for i,a in enumerate(args) if not a.startswith('-'))
 proc=subprocess.Popen(args[first+1:],start_new_session=True)
 def forward(sig,_):
  try: os.killpg(proc.pid,sig)
  except ProcessLookupError: pass
 for sig in (signal.SIGTERM,signal.SIGINT,signal.SIGHUP): signal.signal(sig,forward)
 try: sys.exit(proc.wait(timeout=budget))
 except subprocess.TimeoutExpired:
  forward(signal.SIGTERM,None)
  try: proc.wait(timeout=5)
  except subprocess.TimeoutExpired: forward(signal.SIGKILL,None); proc.wait()
  sys.exit(124)
elif name=='sha256sum': pass
elif name=='mount': touch(P(args[-1])/'.mounted')
elif name=='mountpoint': sys.exit(0 if (P(args[-1])/'.mounted').exists() else 1)
elif name=='umount':
 root=P(args[-1]); assert (root/'.mounted').exists(); shutil.rmtree(root);root.mkdir()
elif name in ('mkfs.ext4','ip','openssl'): pass
elif name=='unshare': os.execvp(args[1],args[1:])
elif name=='dockerd':
 path=next(a.split('=',1)[1] for a in args if a.startswith('--host=unix://'))[7:]
 touch(path)
 (P(path).parent/'fake-daemon.pid').write_text(str(os.getpid()))
 while True: time.sleep(.1)
elif name=='tar': print('{"config":{"digest":"sha256:fixture"}}')
elif name=='python3':
 if args!=['api.py']: os.execv(PYTHON,[PYTHON,*args])
 store=P(os.environ['TRIAL_STORE'])
 for s in ('container','volume','network'): touch(store/s)
 touch(P(os.environ['TEST_READY']))
 if os.environ.get('TEST_WAIT'):
  while True: time.sleep(.1)
 sys.exit(int(os.environ.get('TEST_FAIL','0')))
elif name=='docker':
 assert args[:2]==['--host',os.environ['DOCKER_HOST']]
 assert 'DOCKER_CONTEXT' not in os.environ
 store=P(args[1][7:]).parent; args=args[2:]
 try: os.kill(int((store/'fake-daemon.pid').read_text()),0)
 except (OSError,ValueError): sys.exit(1)
 if args[0]=='info':
  if '--format' in args: print(store/'data')
 elif args[:2]==['image','inspect']: print('sha256:fixture')
 elif args[0]=='inspect': print('{}')
 elif args[0]=='ps' and (store/'container').exists(): print('c123')
 elif args[:2]==['volume','ls'] and (store/'volume').exists(): print('fixture-vol')
 elif args[:2]==['network','ls'] and (store/'network').exists(): print('n123')
 elif args[0]=='rm': (store/'container').unlink()
 elif args[:2]==['volume','rm']:
  if not os.environ.get('TEST_RETAIN'): (store/'volume').unlink()
 elif args[:2]==['network','rm']: (store/'network').unlink()
else: raise AssertionError(name)
'''

class Cleanup(unittest.TestCase):
 def setUp(self):
  self.tmp=pathlib.Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
  self.bin=self.tmp/'bin'; self.bin.mkdir()
  shim=self.bin/'shim.py'; shim.write_text(SHIM.replace('#!PYTHON','#!'+sys.executable).replace('os.execv(PYTHON,[PYTHON,*args])',f'os.execv({sys.executable!r},[{sys.executable!r},*args])'))
  shim.chmod(0o755)
  shims=('sha256sum','mount','mountpoint','umount','mkfs.ext4','ip','openssl','unshare','dockerd','tar','python3','docker')
  if sys.platform=='darwin':
   shims+=('df','awk','stat','truncate','setsid','timeout')
  for n in shims:
   (self.bin/n).symlink_to(shim)
  for n in ('launch.sh','run.sh','api.py','SHA256SUMS','empty.json'):
   (self.tmp/n).write_bytes((HERE/n).read_bytes())
  (self.tmp/'working-data').write_text('must remain')
 def run_trial(self, interrupt=False, **settings):
  env=os.environ.copy(); env.update(settings)
  env.update(PATH=f'{self.bin}:{env["PATH"]}',DOCKER_HOST='unix:///forbidden.sock',DOCKER_CONTEXT='foreign',TEST_READY=str(self.tmp/'ready'))
  p=subprocess.Popen(['sh',str(self.tmp/'launch.sh'),str(self.tmp)],env=env,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True)
  if interrupt:
   end=time.monotonic()+15
   while not (self.tmp/'ready').exists():
    self.assertIsNone(p.poll())
    self.assertLess(time.monotonic(),end)
    time.sleep(.03)
   p.send_signal(signal.SIGTERM)
  out=p.communicate(timeout=28)[0]
  self.assertEqual((self.tmp/'working-data').read_text(),'must remain')
  return p.returncode,out
 def test_success_and_error_are_cleaned(self):
  for fail in ('0','7'):
   code,out=self.run_trial(TEST_FAIL=fail)
   self.assertEqual(code,int(fail),out)
   self.assertIn('TRIAL CLEANUP OK',out)
   self.assertFalse(list(self.tmp.glob('portainer-trial.*')))
 def test_interrupt_is_cleaned(self):
  code,out=self.run_trial(interrupt=True,TEST_WAIT='1')
  self.assertEqual(code,143,out)
  self.assertIn('TRIAL CLEANUP OK',out)
  self.assertFalse(list(self.tmp.glob('portainer-trial.*')))
 def test_parallel_runs_do_not_share_or_remove_each_others_resources(self):
  env=os.environ.copy()
  env.update(PATH=f'{self.bin}:{env["PATH"]}',TEST_WAIT='1',TEST_READY=str(self.tmp/'other-ready'))
  p=subprocess.Popen(['sh',str(self.tmp/'launch.sh'),str(self.tmp)],env=env,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True)
  try:
   end=time.monotonic()+15
   while not (self.tmp/'other-ready').exists():
    self.assertIsNone(p.poll())
    self.assertLess(time.monotonic(),end)
    time.sleep(.03)
   other,=self.tmp.glob('portainer-trial.*')
   code,out=self.run_trial()
   self.assertEqual(code,0,out)
   self.assertTrue((other/'store'/'volume').exists())
   self.assertIsNone(p.poll())
  finally:
   if p.poll() is None: p.send_signal(signal.SIGTERM)
   out=p.communicate(timeout=28)[0]
  self.assertEqual(p.returncode,143,out)
  self.assertFalse(list(self.tmp.glob('portainer-trial.*')))
 def test_false_success_is_rejected_if_volume_left(self):
  code,out=self.run_trial(TEST_RETAIN='1')
  self.assertEqual(code,1,out)
  self.assertIn('TRIAL CLEANUP FAILED',out)
  self.assertEqual(len(list(self.tmp.glob('portainer-trial.*/store/volume'))),1)

if __name__=='__main__': unittest.main()

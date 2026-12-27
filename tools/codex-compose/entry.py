import fcntl,hashlib,stat,sys,socket,socketserver,threading,select,os,http.client,base64,urllib.parse,re,resource,subprocess as sp
from collections import Counter
from pathlib import Path
resource.setrlimit(resource.RLIMIT_CORE,(0,0))
CLOUD='codex-cloud-backend.chatgpt.com'
PUBLIC='fixture.invalid'
def upstream(*a,**k):
 s=socket.socket(socket.AF_UNIX)
 s.settimeout(12)
 s.connect('/root/link/xray.sock')
 return s
class UnixConnect(http.client.HTTPConnection):
 def connect(self):
  self.sock=upstream()
  self._tunnel()
class Local(socketserver.ThreadingTCPServer):
 daemon_threads=True
 def handle_error(self,*a):self.count['local_error']+=1
class Forward(socketserver.BaseRequestHandler):
 def handle(self):
  s=self.server
  c=self.request
  c.settimeout(8)
  header=b''
  while b'\r\n\r\n' not in header:
   b=c.recv(4096)
   if not b or len(header)+len(b)>16384:return
   header+=b
  m=re.fullmatch(rb'CONNECT ([a-z0-9.-]+):443 HTTP/1\.[01]',header.split(b'\r\n',1)[0])
  if not m or m[1].decode() not in s.allowed or s.denied.is_set():
   s.count['not_allowed']+=1
   c.sendall(b'HTTP/1.1 403 Forbidden\r\n\r\n')
   return
  host=m[1].decode()
  up=UnixConnect('localhost',timeout=12)
  try:
   up.set_tunnel(host,443,headers={'Proxy-Authorization':s.auth})
   try:up.connect()
   except OSError as e:
    code=re.search(r'failed: (\d{3})',str(e))
    s.count['connect_'+(code[1] if code else 'error')]+=1
    if code and code[1] in ('401','403','407','451'):s.denied.set()
    c.sendall(b'HTTP/1.1 502 Bad Gateway\r\n\r\n')
    return
   s.count['public' if host==PUBLIC else 'cloud' if host==CLOUD else 'aux']+=1
   c.sendall(b'HTTP/1.1 200 Connection established\r\n\r\n')
   pair=[c,up.sock]
   while True:
    ready=select.select(pair,[],[],60)[0]
    if not ready:return
    for sock in ready:
     data=sock.recv(65536)
     if not data:
      s.count['upstream_eof' if sock==up.sock else 'client_eof']+=1
      return
     s.count['upstream_bytes' if sock==up.sock else 'client_bytes']+=len(data)
     pair[1-pair.index(sock)].sendall(data)
  finally:up.close()

def main():
 os.umask(0o077)
 if os.getuid()!=0 or Path('/root').stat().st_mode&0o077:sys.exit(126)
 selector=Path('/root/selector').stat()
 if selector.st_uid or selector.st_mode&0o077 or not stat.S_ISREG(selector.st_mode):sys.exit(126)
 if not Path('/root/link/xray.sock').is_socket():sys.exit(126)
 with open('/usr/local/bin/codex','rb') as f:
  if hashlib.file_digest(f,'sha256').hexdigest()!='046cfe6da4cb02263537141873d63f8a7b457062aabc4a47d99a08c37ccec51b':sys.exit(126)
 raw=Path('/root/selector').read_text().strip()
 u=urllib.parse.urlsplit(raw)
 assert u.scheme=='http' and u.hostname=='127.0.0.1' and u.username and u.password
 server=Local(('127.0.0.1',0),Forward)
 server.auth='Basic '+base64.b64encode(urllib.parse.unquote_to_bytes(u.username)+b':'+urllib.parse.unquote_to_bytes(u.password)).decode()
 del raw,u
 server.allowed={CLOUD,'chatgpt.com'}
 server.count=Counter()
 server.denied=threading.Event()
 threading.Thread(target=server.serve_forever,daemon=True).start()
 url='http://127.0.0.1:'+str(server.server_address[1])
 env=dict(HOME='/home/codex',TERM='xterm-256color',PATH='/usr/local/bin:/usr/bin:/bin',HTTPS_PROXY=url,HTTP_PROXY=url,http_proxy=url,https_proxy=url,NO_PROXY='localhost,127.0.0.1')
 if Path('/opt/console_server.py').is_file():
  if len(sys.argv)!=1 or os.environ.get('CRAFT_TRUSTED') or os.path.ismount('/home/codex/.codex') or Path('/work').exists():
   sys.exit(126)
  env['CODEX_HOME']='/home/codex/operator'
  check=sp.run(['/usr/local/bin/python3','-IB','/opt/preflight.py'],
               user=1002,group=1003,extra_groups=(),env=env,cwd='/tmp',
               stdin=sp.DEVNULL,capture_output=True,timeout=28)
  if check.returncode or server.count['cloud']!=1 or server.denied.is_set():
   sys.exit(125)
  out=Path('/console')
  if out.stat().st_uid or out.stat().st_mode&0o022:sys.exit(126)
  lock=os.open(out, os.O_RDONLY|os.O_DIRECTORY)
  fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
  for item in out.iterdir():
   if item.is_symlink() or item.stat().st_uid:sys.exit(126)
   if item.name=='codex' and item.is_file() and item.read_bytes()==Path('/root/client').read_bytes():continue
   if item.name=='console.sock' and item.is_socket():continue
   sys.exit(126)
  endpoint=out/'console.sock'
  if endpoint.is_socket():
   with socket.socket(socket.AF_UNIX) as check:
    check.settimeout(1)
    try:check.connect(str(endpoint))
    except ConnectionRefusedError:endpoint.unlink()
    else:sys.exit(126)
  client=out/'codex'
  if not client.exists():
   with client.open('xb') as f:f.write(Path('/root/client').read_bytes())
  client.chmod(0o755)
  listener=socket.socket(socket.AF_UNIX)
  os.setegid(1003)
  try:
   os.umask(0o117)
   listener.bind('/console/console.sock')
  finally:
   os.setegid(0)
   os.umask(0o077)
  listener.listen(8)
  env['LISTENER_FD']=str(listener.fileno())
  return sp.run(['/usr/local/bin/python3','-IB','/opt/console_server.py'],pass_fds=(listener.fileno(),),
                user=1002,group=1003,extra_groups=(),env=env,cwd='/tmp').returncode
 command=['/usr/local/bin/codex',*sys.argv[1:]]
 result=sp.run(command,user=1002,group=1003,extra_groups=(),env=env,cwd=os.getcwd(),close_fds=True)
 return result.returncode
try:sys.exit(main())
except Exception as e:
 print('bridge setup failure',type(e).__name__,file=sys.stderr)
 sys.exit(1)

from contextlib import closing
import http.client,json,os,socket,ssl,subprocess,time
from pathlib import Path
ip="172.30.251.10"
hostname="portainer.fixture.invalid"
context=ssl.create_default_context(cafile=str(Path(os.environ["TRIAL_STORE"])/"credentials/tls.crt"))
class Connection(http.client.HTTPSConnection):
 def connect(self):
  self.sock=self._context.wrap_socket(socket.create_connection((ip,9443),timeout=10),server_hostname=hostname)

def api(method,path,token=None,data=None,expected=(200,)):
 with closing(Connection(hostname,context=context,timeout=15)) as conn:
  headers={"Content-Type":"application/json"}
  if token:
   headers["Authorization"]="Bearer "+token
  conn.request(method,"/api"+path,json.dumps(data) if data is not None else None,headers)
  response=conn.getresponse()
  raw=response.read()
  if response.status not in expected:
   if path.startswith("/stacks/create/"):
    print("stack_error="+str(json.loads(raw).get("message", ""))[:300],flush=True)
   raise SystemExit(f"{method} {path.split('?')[0]}: HTTP {response.status}")
  return response.status,json.loads(raw) if raw else None

def login(user,password):
 return api("POST","/auth",data={"Username":user,"Password":password})[1]["jwt"]

for _ in range(30):
 try:
  admin=login("admin",(Path(os.environ["TRIAL_STORE"])/"credentials/admin").read_text().strip())
  break
 except (OSError,http.client.HTTPException):
  time.sleep(1)
else:
 raise SystemExit("Portainer private HTTPS not ready")
print("cold_admin_auth=pass",flush=True)
endpoints=api("GET","/endpoints",admin)[1]
assert len(endpoints)==1 and endpoints[0]["URL"]=="unix:///var/run/docker.sock"
endpoint=endpoints[0]["Id"]
query=f"?endpointId={endpoint}"
def docker(*args):
 return subprocess.check_output(["docker",*args],text=True,timeout=15).strip()
image=docker("image","inspect","python:3.13-alpine","--format","{{.Id}}")
source=json.loads(subprocess.check_output(["tar","-xOf","python.tar","upstream-manifest.json"]))["config"]["digest"]
assert image==source
def render(lane):
 code=("from pathlib import Path; from http.server import HTTPServer,SimpleHTTPRequestHandler; "
       "p=Path('/state/marker'); p.write_text(p.read_text() if p.exists() else '"+lane+"'); "
       "HTTPServer(('127.0.0.1',8080),SimpleHTTPRequestHandler).serve_forever()")
 return json.dumps({"services":{"synthetic":{"image":image,"pull_policy":"never",
   "command":["python","-c",code],"volumes":["state:/state"],
   "healthcheck":{"test":["CMD","python","-c","import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/',timeout=3)"],"interval":"2s","timeout":"4s","retries":10}}},"volumes":{"state":{}}})
def observation(name,lane):
 for _ in range(20):
  cid=docker("ps","-q","--filter","label=com.docker.compose.project="+name,"--filter","label=com.docker.compose.service=synthetic")
  if cid and docker("inspect",cid,"--format","{{.Image}} {{.State.Health.Status}}")==image+" healthy":
   assert docker("exec",cid,"cat","/state/marker")==lane
   return docker("inspect",cid,"--format",'{{range .Mounts}}{{if eq .Destination "/state"}}{{.Name}}{{end}}{{end}}')
  time.sleep(1)
 raise SystemExit("independent digest/health did not match")
def up(lane,accepted=None):
 name="fixture-"+lane
 if lane=="prod" and accepted!=(image,True):
  return None
 listed=api("GET","/stacks",admin)[1]
 matches=[s for s in listed if s["Name"]==name and s["EndpointId"]==endpoint]
 assert len(matches)<=1
 if not matches:
  stack=api("POST","/stacks/create/standalone/string"+query,admin,{"Name":name,"StackFileContent":render(lane),"Env":[]})[1]
 else:
  stack=matches[0]
  api("PUT","/stacks/"+str(stack["Id"])+query,admin,{"StackFileContent":render(lane),"Env":[],"PullImage":False,"Prune":False})
 return stack,observation(name,lane)
assert up("prod",(image,False)) is None
assert up("prod",("sha256:"+"0"*64,True)) is None
assert not api("GET","/stacks",admin)[1]
test, test_volume=up("test")
prod, prod_volume=up("prod",(image,True))
for lane,original,volume in (("test",test,test_volume),("prod",prod,prod_volume)):
 repeated, current_volume=up(lane,(image,True))
 assert repeated["Id"]==original["Id"] and current_volume==volume
assert test_volume != prod_volume
print("two_stacks_cold_repeat_digest_health_volume=pass",flush=True)
print("trial_fixture_named_volumes=2",flush=True)

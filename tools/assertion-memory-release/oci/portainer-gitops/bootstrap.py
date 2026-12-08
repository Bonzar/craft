"""One private host config → two tightly scoped existing Portainer TEST Git stacks."""
import argparse, ipaddress, json, os, re, ssl, stat
import urllib.parse, urllib.request
from advance import no_duplicates

REPOSITORY='https://github.com/Bonzar/craft'
NAMES={'base':'craft-base-test','visual':'craft-visual-test'}
POLL='5m'
SOURCE='craft-test-release-source'
KEY=re.compile('[A-Z][A-Z0-9_]{0,80}\\Z')

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kw):return None

def require(condition):
    if not condition:raise ValueError('Portainer TEST configuration or readback does not match')

def desired(product,env,stage='test'):
    require(stage in ('test','prod'))
    require(type(env) is dict and all(KEY.fullmatch(k) and isinstance(v,str) and '\x00' not in v
            for k,v in env.items()))
    return dict(Name=NAMES[product] if stage=='test' else 'craft-'+product+'-prod',
        RepositoryReferenceName='refs/heads/delivery/portainer/'+product+'-'+stage,
        ComposeFile='compose.json', AutoUpdate={'Interval':POLL}, Env=[{'name':k,'value':v} for k,v in sorted(env.items())])

def configure(call, profiles, *, prod=None):
    require(profiles is not None or prod is not None)
    specs=[]
    for stage, selected in (('test', profiles), ('prod', prod)):
        if selected is not None:
            require(type(selected) is dict and set(selected)==set(NAMES))
            specs.extend(desired(k,selected[k],stage) for k in NAMES)
    endpoints=call('GET','/endpoints')
    matches=[e['Id'] for e in endpoints if e.get('URL')=='unix:///var/run/docker.sock']
    require(len(matches)==1 and type(matches[0]) is int and matches[0]>0)
    endpoint=matches[0]
    endpoint_query='?endpointId='+str(endpoint)
    current=call('GET','/stacks')
    existing=[]
    sources=call('GET','/gitops/sources?type=git')
    hits=[src for src in sources if src.get('name')==SOURCE or src.get('url')==REPOSITORY]
    require(len(hits)<=1)
    def validate_source(src):
        require(src.get('name')==SOURCE and src.get('url')==REPOSITORY and
                src.get('interval')==POLL and src.get('status')!='error' and
                type(src.get('id')) is int and src['id']>0)
        return src['id']
    source_id=validate_source(hits[0]) if hits else None
    def verify(s,d):
        g=s.get('GitConfig') or {}
        u=s.get('AutoUpdate') or {}
        require(s.get('Name')==d['Name'] and s.get('EndpointId')==endpoint and
            source_id is not None and s.get('GitSourceId')==source_id and
            g.get('URL')==REPOSITORY and not g.get('TLSSkipVerify') and g.get('ReferenceName')==d['RepositoryReferenceName']
            and g.get('ConfigFilePath')==d['ComposeFile'] and u.get('Interval')==POLL
            and not u.get('Webhook') and not u.get('ForceUpdate')
            and sorted((e['name'],e['value']) for e in s.get('Env',[]))==
                sorted((e['name'],e['value']) for e in d['Env']))
    # Refuse to adopt or rewrite string/legacy stacks, and validate both
    # profiles before a single write. Existing names on other endpoints fail.
    for d in specs:
        hits=[s for s in current if s.get('Name')==d['Name']]
        require(len(hits)<=1)
        if hits:
            s=hits[0];require(type(s.get('Id')) is int and s['Id']>0)
            verify(call('GET','/stacks/'+str(s['Id'])),d)
        existing.append(bool(hits))
    if source_id is None:
        new=call('POST','/gitops/sources/git',{'name':SOURCE,'url':REPOSITORY,'interval':POLL,
                     'tlsSkipVerify':False,'public':False,'administratorsOnly':True})
        require(type(new.get('id')) is int and new['id']>0)
        fresh=call('GET','/gitops/sources?type=git')
        matches=[src for src in fresh if src.get('id')==new['id']]
        require(len(matches)==1)
        source_id=validate_source(matches[0])
    for was_present,d in zip(existing,specs):
        if not was_present:
            result=call('POST','/stacks/create/standalone/repository'+endpoint_query,{**d,'SourceID':source_id})
            require(type(result.get('Id')) is int and result['Id']>0)
            verify(call('GET','/stacks/'+str(result['Id'])),d)
    return dict(stacks=len(specs),created=existing.count(False),verified_git_configuration=True)

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('private_config')
    args=parser.parse_args()
    fd=os.open(args.private_config,os.O_RDONLY|os.O_NOFOLLOW)
    with os.fdopen(fd) as inp:
        st=os.fstat(inp.fileno())
        require(stat.S_ISREG(st.st_mode) and st.st_uid==os.geteuid() and st.st_nlink==1 and
                st.st_mode&0o077==0 and 0<st.st_size<=131072)
        p=json.load(inp,object_pairs_hook=no_duplicates)
    require(set(p)=={'portainer_origin','portainer_ca','portainer_api_key','test'})
    origin=p['portainer_origin']; u=urllib.parse.urlsplit(origin)
    require(u.scheme=='https' and u.hostname is not None and ipaddress.ip_address(u.hostname).is_loopback and
        u.port is not None and not(u.username or u.password or u.path or u.query or u.fragment))
    token=p['portainer_api_key']
    require(isinstance(token,str) and re.fullmatch(r'[A-Za-z0-9_./+\-=]{12,512}',token))
    opener=urllib.request.build_opener(NoRedirect(),urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=ssl.create_default_context(cafile=p['portainer_ca'])))
    def call(method,path,body=None):
        data=json.dumps(body).encode() if body is not None else None
        r=urllib.request.Request(origin+'/api'+path,data=data,method=method,
             headers={'X-API-Key':token,'Content-Type':'application/json','Accept':'application/json'})
        with opener.open(r,timeout=45) as response:
            raw=response.read(524289)
            require(len(raw)<=524288)
            return json.loads(raw)
    print(json.dumps(configure(call,p['test'])),flush=True)
if __name__=='__main__':
    try:main()
    except Exception as e:
        # Never echo Portainer errors, config values or authorization headers.
        raise SystemExit('Portainer TEST bootstrap stopped: '+type(e).__name__) from None

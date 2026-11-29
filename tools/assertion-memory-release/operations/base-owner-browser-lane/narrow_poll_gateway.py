"""Offline four-GET OpenAPI transform; prints a candidate, never applies it."""
import argparse
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from urllib.parse import urlsplit

INTEGRATION='x-yc-apigateway-integration'
SELECTORS=('mode','at','history','undated','session_id','run_id','output_snapshot_id')
CAPS='/api/v1/capabilities'
GRAPH='/api/v1/graph'
COMPONENT=GRAPH+'/{revision}/{component}'
EVENT='/api/v1/events'
QUERY={CAPS:('queue_status','limit','offset'), GRAPH:SELECTORS,
       COMPONENT:('offset','limit','q','sort','epoch'),
       EVENT:('wire','delivery','epoch','revision','after',*SELECTORS)}
HEADERS=('Cookie','Origin','Sec-Fetch-Site','Accept','Accept-Encoding')
COMPONENTS=('nodes.bin','edges.bin','topics','sessions','identities')


def load(path):
    def distinct(pairs):
        d=dict(pairs)
        if len(d)!=len(pairs):
            raise ValueError('duplicate JSON key')
        return d
    return json.loads(Path(path).read_bytes(), object_pairs_hook=distinct)


def canonical(value):
    return (json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=True,allow_nan=False)+'\n').encode()


def query_parameter(name):
    return {'name':name,'in':'query','required':False,'schema':{'type':'string'}}


def candidate(before, *, expected_sha, origin, prefix, integrations):
    if sha256(canonical(before)).hexdigest()!=expected_sha:
        raise ValueError('Gateway preimage changed')
    base=urlsplit(origin)
    if (base.scheme!='https' or not base.netloc or base.username or base.password
            or base.path or base.query or base.fragment or base.geturl()!=origin
            or not prefix.startswith('/__') or any(c not in '/_abcdefghijklmnopqrstuvwxyz0123456789-' for c in prefix)
            or prefix.endswith('/') or '//' in prefix):
        raise ValueError('Expected explicitly reviewed HTTPS carrier and prefix')
    if set(integrations)!=set(QUERY):
        raise ValueError('Need four independently reviewed exact GET integrations')
    result=deepcopy(before)
    paths=result['paths']
    if EVENT in paths:
        raise ValueError('Events path already exists; review drift')
    for path,names in QUERY.items():
        integration=deepcopy(integrations[path])
        if (type(integration) is not dict or not set(integration)<={'type','method','url','headers','query','timeouts'}
                or integration.get('type')!='http' or integration.get('method')!='GET'
                or integration.get('url')!=origin+prefix+path
                or integration.get('headers')!={key:'{'+key+'}' for key in HEADERS}
                or integration.get('query')!={key:'{'+key+'}' for key in names}):
            raise ValueError('Unexpected carrier URL, method, headers or query')
        if path==EVENT:
            paths[path]={'get':{'responses':{'200':{'description':'Finite owner graph update'}}}}
        group=paths[path]
        if '$ref' in group or 'parameters' in group or 'get' not in group:
            raise ValueError('Review path inheritance or missing old GET first')
        operation=group['get']
        if '$ref' in operation or (path!=EVENT and INTEGRATION not in operation):
            raise ValueError('Invalid old GET')
        params=operation.get('parameters',[])
        if (type(params) is not list or any(type(p) is not dict or '$ref' in p for p in params)
                or any(p.get('in')=='query' and p.get('name') not in names for p in params)):
            raise ValueError('Existing parameter is not explicitly preserved')
        # Preserve old declarations, including security/response fields. Add
        # only literal wire/header declarations referenced by the integration.
        params=deepcopy(params)
        for key in names:
            if not any(p.get('in')=='query' and p.get('name')==key for p in params):
                params.append(query_parameter(key))
        for key in HEADERS:
            if not any(p.get('in')=='header' and p.get('name')==key for p in params):
                params.append({'name':key,'in':'header','required':False,'schema':{'type':'string'}})
        if path==COMPONENT:
            parts=[p for p in params if p.get('in')=='path' and p.get('name')=='component']
            if (len(parts)!=1 or tuple(parts[0].get('schema',{}).get('enum',[]))
                    not in (COMPONENTS[:-1],('nodes.bin','edges.bin','sessions','topics'))):
                raise ValueError('Component constraint differs from reviewed predecessor')
            parts[0]['schema']['enum']=list(COMPONENTS)
        if path==EVENT:
            # Match the existing Graph read edge requirement, never laxer.
            graph=paths[GRAPH]['get']
            if 'security' in graph:
                operation['security']=deepcopy(graph['security'])
        operation['parameters']=params
        operation[INTEGRATION]=integration
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('before')
    parser.add_argument('integrations')
    parser.add_argument('--expected-sha',required=True)
    parser.add_argument('--carrier-origin',required=True)
    parser.add_argument('--carrier-prefix',required=True)
    args=parser.parse_args()
    result=candidate(load(args.before),expected_sha=args.expected_sha,origin=args.carrier_origin,
                     prefix=args.carrier_prefix,integrations=load(args.integrations))
    import sys
    sys.stdout.buffer.write(canonical(result))


if __name__=='__main__':
    main()

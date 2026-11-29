from copy import deepcopy
from hashlib import sha256
from unittest import TestCase,main
from narrow_poll_gateway import *


class Narrow(TestCase):
    def setUp(self):
        self.origin='https://synthetic-carrier.example'
        self.prefix='/__fictional_owner'
        self.before={'openapi':'3.0.0','security':[{'existing':[]}],
                     'paths':{'/visual':{'get':{'static':True}},'/memory':{'post':{'private':True}}}}
        for path in (CAPS,GRAPH,COMPONENT):
            self.before['paths'][path]={'get':{INTEGRATION:{'old':True},'security':[{'some-existing':[]}]},
                                        'post':{'leave':'unchanged'}}
        self.before['paths'][COMPONENT]['get']['parameters']=[
            {'in':'path','name':'revision','required':True,'schema':{'type':'string'}},
            {'in':'path','name':'component','required':True,'schema':{'type':'string','enum':list(COMPONENTS[:-1])}}]
        self.routes={path:{'type':'http','method':'GET','url':self.origin+self.prefix+path,
            'headers':{k:'{'+k+'}' for k in HEADERS},'query':{k:'{'+k+'}' for k in names}}
            for path,names in QUERY.items()}
        self.pin=sha256(canonical(self.before)).hexdigest()

    def result(self):
        return candidate(self.before,expected_sha=self.pin,origin=self.origin,
                         prefix=self.prefix,integrations=self.routes)

    def test_only_four_gets_change_and_prior_is_exact_inverse(self):
        source=deepcopy(self.before)
        change=self.result()
        restored=deepcopy(change)
        self.assertEqual(set(change['paths'][EVENT]),{'get'})
        self.assertEqual(change['paths'][EVENT]['get']['security'],source['paths'][GRAPH]['get']['security'])
        self.assertNotIn('Authorization',change['paths'][EVENT]['get'][INTEGRATION]['headers'])
        self.assertNotIn('*',change['paths'][EVENT]['get'][INTEGRATION]['query'])
        del restored['paths'][EVENT]
        for path in (CAPS,GRAPH,COMPONENT):
            self.assertNotEqual(restored['paths'][path]['get'],source['paths'][path]['get'])
            restored['paths'][path]['get']=source['paths'][path]['get']
        self.assertEqual(self.before,source)
        self.assertEqual(restored,source)

    def test_drift_public_write_header_passthrough_and_wrong_upstream_denied(self):
        for bad in ({'method':'POST'},{'headers':{'*':'*'}},{'url':'https://other.example/events'}):
            old=deepcopy(self.routes[EVENT])
            self.routes[EVENT].update(bad)
            with self.assertRaises(ValueError):self.result()
            self.routes[EVENT]=old
        self.before['paths']['/unexpected']={}
        with self.assertRaises(ValueError):self.result()

if __name__=='__main__':main()

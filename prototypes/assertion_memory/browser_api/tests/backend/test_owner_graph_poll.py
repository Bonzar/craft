"""Finite owner polling keeps existing graph scope and never returns cold bytes."""
from json import loads
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from urllib.parse import urlencode

from starlette.requests import Request
from prototypes.assertion_memory.browser_api.common import APIError, selector
from prototypes.assertion_memory.browser_api.database_generation import epoch_name
from prototypes.assertion_memory.browser_api.owner_graph_stream import owner_graph_events


class OwnerGraphPollTest(IsolatedAsyncioTestCase):
    generation=(1,2,'0'*32)
    revision='a'*32

    def fixture(self, *, signed=True, site='same-origin', params=None, ready=True):
        selected=selector({})
        tip=NS(manifest={'selector':selected},revision=self.revision)
        async def ensure(query):
            self.assertEqual(query,selected)
            return tip if ready else None
        manager=NS(cursor=3,graphs={self.revision:tip},latest={'view':self.revision},
                   key=lambda _: 'view',sync_generation=lambda:self.generation,ensure=ensure,journal=[])
        app=NS(state=NS(owner_graph_stream=True,owner=NS(session=lambda _: 'fixture' if signed else None),
                        public_origin='https://fixture.invalid',manager=manager))
        query={'wire':'graph-v1','delivery':'poll','epoch':epoch_name(self.generation),
               'revision':self.revision,'after':'1'}
        query.update(params or {})
        return Request({'type':'http','method':'GET','raw_path':b'/api/v1/events','app':app,
                        'query_string':urlencode(query).encode(),
                        'headers':[(b'sec-fetch-site',site.encode())]})

    async def test_auth_closed_and_unchanged_owner_reply_is_finite(self):
        for request in (self.fixture(signed=False),self.fixture(site='cross-site')):
            with self.assertRaises(APIError) as caught:
                await owner_graph_events(request)
            self.assertEqual(caught.exception.status,401)
        response=await owner_graph_events(self.fixture())
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.media_type,'application/json')
        data=loads(response.body)
        self.assertEqual(data['events'],[['caught-up',{'epoch':epoch_name(self.generation),
                            'revision':self.revision,'cursor':'3'}]])
        self.assertLess(len(response.body),512)

    async def test_warm_checkpoint_returns_retained_delta_and_caught_up(self):
        request=self.fixture()
        manager=request.app.state.manager
        selection=selector({})
        target='b'*32
        manager.graphs[target]=NS(revision=target,manifest={'revision':target,'selector':selection})
        manager.latest['view']=target
        manager.journal=[(2,'delta',{'base_revision':self.revision,'revision':target,
                         'cursor':'2','upsert_nodes':[{'id':'new','ordinal':1,'position':[0,0,0]}]})]
        response=await owner_graph_events(request)
        events=loads(response.body)['events']
        self.assertEqual([kind for kind,_ in events],['delta','caught-up'])
        self.assertEqual(events[0][1]['base_revision'],self.revision)
        self.assertEqual(events[0][1]['upsert_nodes'][0]['id'],'new')
        self.assertEqual(events[1][1]['revision'],target)

    async def test_changed_epoch_and_expired_checkpoint_never_send_legacy_graph(self):
        for key,value,reason in (
            ('epoch','b'*64,'epoch_changed'),('revision','b'*32,'checkpoint_expired'),
        ):
            response=await owner_graph_events(self.fixture(params={key:value}))
            self.assertEqual(loads(response.body)['events'],[['reset',{'epoch':epoch_name(self.generation),
                                                                      'reason':reason}]])
        response=await owner_graph_events(self.fixture(ready=False))
        self.assertEqual(response.status_code,202)
        self.assertEqual(loads(response.body),{'status':'preparing'})

    def test_asset_is_sliced_under_gateway_limit_from_exact_immutable_file(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from prototypes.assertion_memory.browser_api.owner_graph_stream import poll_asset_slice, POLL_ASSET_BYTES
        with TemporaryDirectory() as work:
            graph=NS(directory=Path(work))
            body=b'a'*POLL_ASSET_BYTES+b'b'*POLL_ASSET_BYTES+b'c'*(POLL_ASSET_BYTES+1)
            asset=graph.directory/'nodes.bin'
            asset.write_bytes(body)
            pages=[poll_asset_slice(graph,'nodes.bin',offset)
                   for offset in range(0,len(body),POLL_ASSET_BYTES)]
            self.assertEqual([len(page) for page in pages],[POLL_ASSET_BYTES]*3+[1])
            self.assertEqual(b''.join(pages),body)
            with self.assertRaises(ValueError):
                poll_asset_slice(graph,'nodes.bin',len(body)+1)
            asset.rename(graph.directory/'another')
            asset.symlink_to(graph.directory/'another')
            with self.assertRaises(OSError):
                poll_asset_slice(graph,'nodes.bin',0)

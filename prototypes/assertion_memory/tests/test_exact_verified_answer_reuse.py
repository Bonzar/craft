"""Reviewed equality uses immutable evidence, not phrasing or label alone."""
from types import SimpleNamespace
import unittest

from ..capture_question_research import QuestionResearch


class ExactVerifiedAnswerReuse(unittest.TestCase):
    def test_unbound_question_requires_same_exact_current_evidence(self):
        asked='Did the archive receive the form?'
        text='The archive received the form.'
        raw={'event_id':'raw-author-one','span':{'start':3,'end':28},'meaning':text}
        fact={'thought_id':'prior-fact','version':2,'span':{'start':0,'end':25},'meaning':text}
        time={'date':'2026-04-13','time':None,'timezone':'Europe/Paris','part_of_day':None}
        supplied=[dict(raw),dict(fact,observed_head_version=2)]
        parent=SimpleNamespace(id='prior-fact',version=2,bases=[raw])
        exact=[dict(fact,content_hash='published'),dict(raw,content_hash='posted')]
        for mode,wants in (('same_unmapped',True),('different_actor',False),('different_role',False),
                           ('different_raw_basis',False),('different_revision',False),('different_date',False),
                           ('different_precision',False),('recent_but_ambiguous',False),('another_scope',False),
                           ('stale',False),('parallel',False),('unreviewed',False)):
            with self.subTest(mode=mode):
                refs=[dict(x) for x in exact]
                metadata={'verification':'pending' if mode=='unreviewed' else 'accepted','event_time':dict(time)}
                if mode=='different_actor':refs[1]['event_id']='raw-another-speaker'
                if mode=='different_role':refs[1]['event_id']='raw-assistant'
                if mode=='different_raw_basis':refs[1]['span']={'start':4,'end':28}
                if mode=='different_revision':refs[0]['version']=3
                if mode=='different_date':metadata['event_time']['date']='2026-04-14'
                if mode=='different_precision':metadata['event_time']['time']='08:10'
                if mode=='recent_but_ambiguous':refs.append({'event_id':'raw-other-referent'})
                row=SimpleNamespace(id='authoritative',version=1,origin={'kind':'inference'},
                                    metadata=metadata,text=text,bases=refs)
                selection=SimpleNamespace(capture_bound=True,permits_capture_event=lambda key:key=='raw-author-one',
                    get=lambda *p:parent if p==('prior-fact',2) else None,
                    list_thoughts=lambda:[] if mode=='another_scope' else [row])
                engine=SimpleNamespace(thoughts=selection,_is_parallel_alternative=lambda _:mode=='parallel',
                    _fresh=lambda _:mode!='stale',question_texts=lambda _:['What entered the archive?'])
                research=QuestionResearch(engine,asked)
                selected=research.matching_sibling_answer(asked,{'text':text,'event_time':time},supplied,
                    'raw-author-one')
                self.assertIs(selected,row if wants else None)

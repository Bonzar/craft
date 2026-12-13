"""Lossless fragment catalog; model selections never generate source addresses."""
from dataclasses import dataclass
import re
from .model import ModelError


@dataclass(frozen=True)
class Fragment:
    option:int
    record_index:int
    start:int
    end:int
    text:str


def _spans(text):
    start=0
    ends=[match.end() for match in re.finditer(r'(?<=[.!?;])\s+|\n+',text)]
    for end in [*ends,len(text)]:
        if end>start and text[start:end].strip():
            yield start,end
            start=end
    if start<len(text):
        yield start,len(text)


class PreparedSupport:
    def __init__(self,records,bases,*,read_owner_correction=None):
        if len(records)!=len(bases):raise ModelError('support material and pinned bindings must align')
        self.records,self.bases=records,bases
        self.read_owner_correction=read_owner_correction
        self.fragments=[];self.wire=[]
        for index,(record,basis) in enumerate(zip(records,bases)):
            text=record.get('text')
            owner=isinstance(basis,dict) and 'owner_correction' in basis
            if owner:
                self._assert_owner(record,basis)
            elif record.get('role')=='owner_correction' or record.get('verification')=='owner_attestation':
                raise ModelError('Owner correction must have a typed, server-bound basis')
            eligible=(isinstance(text,str) and record.get('role') not in ('question','whole_refresh_scope','external_dialogue_context')
                and isinstance(basis,dict) and (owner or 'event_id' in basis or ('thought_id' in basis and 'version' in basis)))
            if not eligible:
                self.wire.append(dict(record));continue
            fragments=[]
            spans=[(0,len(text))] if record.get('whole_reference') else _spans(text)
            for start,end in spans:
                fragment=Fragment(len(self.fragments),index,start,end,text[start:end])
                if not fragment.text.strip() and fragments:
                    previous=self.fragments.pop();fragments.pop()
                    fragment=Fragment(previous.option,index,previous.start,end,text[previous.start:end])
                self.fragments.append(fragment)
                fragments.append({'option':fragment.option,'text':fragment.text})
            if ''.join(item['text'] for item in fragments)!=text:
                raise ModelError('prepared support did not preserve every input character')
            self.wire.append({**{key:value for key,value in record.items() if key!='text'},'fragments':fragments})

    def _assert_owner(self,record,basis):
        if not callable(self.read_owner_correction):
            raise ModelError('Owner correction requires an admitted read snapshot')
        expected,binding=self.read_owner_correction(basis)
        if (record!=expected or basis.get('owner_correction')!=binding.get('owner_correction')
                or basis.get('span')!=binding.get('span')):
            raise ModelError('Owner correction material does not match its exact signed evidence')

    def _basis(self,fragment):
        basis=dict(self.bases[fragment.record_index])
        if self.records[fragment.record_index].get('whole_reference'):
            return basis
        offset=basis.get('span',{}).get('start',0)
        if 'owner_correction' in basis:
            record=self.records[fragment.record_index]
            self._assert_owner(record,basis)
            selected=dict(basis,span={'start':offset+fragment.start,'end':offset+fragment.end})
            exact,binding=self.read_owner_correction(selected)
            if exact.get('text')!=fragment.text or binding!=selected:
                raise ModelError('Selected owner correction span changed')
            return dict(selected,meaning=fragment.text)
        basis.pop('content_hash',None)  # The publisher hashes this newly selected exact span.
        return dict(basis,span={'start':offset+fragment.start,'end':offset+fragment.end},meaning=fragment.text)

    def resolve(self,choices):
        if not isinstance(choices,list) or not choices or any(type(value) is not int or not 0<=value<len(self.fragments) for value in choices):
            raise ModelError('support must select existing prepared fragment options')
        fragments=[self.fragments[value] for value in dict.fromkeys(choices)]
        indexes=list(dict.fromkeys(item.record_index for item in fragments))
        return [self.records[index] for index in indexes],[self._basis(item) for item in fragments]

    def selected_packet(self,selections):
        for record,basis in zip(self.records,self.bases):
            if isinstance(basis,dict) and 'owner_correction' in basis:
                self._assert_owner(record,basis)
        owners={option:[] for option in range(len(self.fragments))}
        for index,choices in enumerate(selections):
            for option in choices:owners[option].append(index)
        return [dict(record,fragments=[dict(fragment,selected_for_grounding=bool(owners[fragment['option']]),
            selected_by=owners[fragment['option']]) for fragment in record['fragments']])
            if 'fragments' in record else dict(record) for record in self.wire]

    def options_for_bases(self,bases):
        result=[]
        for fragment in self.fragments:
            actual=self._basis(fragment)
            for basis in bases:
                same=all(actual.get(key)==basis.get(key) for key in ('event_id','thought_id','version','owner_correction'))
                span=basis.get('span')
                if same and (span is None or (span['start']<=actual['span']['start'] and actual['span']['end']<=span['end'])):
                    result.append(fragment.option);break
        return result


def prepare_support(records,bases,*,read_owner_correction=None):
    return PreparedSupport(records,bases,read_owner_correction=read_owner_correction)

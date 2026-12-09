import {test} from 'node:test';
import assert from 'node:assert/strict';
import {runInNewContext} from 'node:vm';
import {fileURLToPath} from 'node:url';
import {versionableBundle} from './bundle.mjs';
import {canonicalReaderUrl,relationGroup} from './reader-relations-overlay.mjs';

test('serializer preserves a reloadable ordered current-card URL without affecting filtered URLs',()=>{
  for(const view of ['', 'view=kaeru&']){
    const front='https://owner.test/visual/?';
    const id='thought-version%3Ax%252Fy%3A3';
    for(const history of ['', '&history=1']){
      const target='kind=node&id='+id+'&mode=current'+history+(view?'&view=kaeru':'');
      assert.equal(canonicalReaderUrl(new URL(front+view+'kind=node&id='+id+'&provider_id=stock&mode=current'+history)).href,front+target);
    }
    assert.equal(canonicalReaderUrl(new URL(front+view+'mode=current')).search,view?'?view=kaeru':'');
  }
  assert.equal(canonicalReaderUrl(new URL('https://owner.test/visual/?kind=node&id=thought-version%3Ax%3A1&provider_id=stock&layout=connections&mode=current&history=1')).search,'?kind=node&id=thought-version%3Ax%3A1&mode=current&history=1&layout=connections');
  const filtered=new URL('https://owner.test/visual/?view=kaeru&kind=node&id=thought-version%3Ax%3A1&mode=current&session_id=42');
  assert.equal(canonicalReaderUrl(new URL(filtered)).href,filtered.href);
});

const edge=(from_id,to_id,kind='thought_basis',id=to_id)=>({from_id,to_id,kind,id});
test('semantic direction follows exact native basis edges, opaque and symmetric relationships stay generic',()=>{
  assert.equal(relationGroup(edge('a','b'),'a'),'На чём основана эта мысль');
  assert.equal(relationGroup(edge('a','b'),'b'),'Что на неё опирается');
  assert.equal(relationGroup(edge('a','b','depends_on'),'b'),'Что на неё опирается');
  for(const kind of ['thought_relation','contradicts','related','supports'])
    assert.equal(relationGroup(edge('a','b',kind),'a'),'Другие связи');
  assert.equal(relationGroup(edge('a','a'),'a'),'Другие связи');
  assert.equal(relationGroup(edge('x','y'),'a'),'Другие связи');
});

class Element {
  constructor(tagName){this.tagName=tagName;this.items=[];this.events={};this.hidden=false;this.textContent=''}
  append(...items){for(const it of items)it.parent=this;this.items.push(...items)}
  prepend(it){it.parent=this;this.items.unshift(it)}
  before(it){it.parent=this.parent;this.parent.items.splice(this.parent.items.indexOf(this),0,it)}
  remove(){this.parent.items.splice(this.parent.items.indexOf(this),1)}
  addEventListener(name,callback){this.events[name]=callback}
  emit(name){this.events[name]?.()}
  focus(){this.focused=true}
  *walk(){yield this;for(const x of this.items)yield* x.walk()}
}
const find=(e,predicate)=>[...e.walk()].filter(predicate);
const cycle=()=>new Promise(resolve=>setImmediate(resolve));
test('production packed reader gates previews, pins version, caps requests, and restores exact back state',async()=>{
  const files=await versionableBundle(fileURLToPath(new URL('.',import.meta.url)));
  const js=Object.entries(files).find(([name])=>/^assets\/index-.*\.js$/.test(name))[1].toString();
  const start=js.indexOf('const releaseRelationGroup=');
  const end=js.indexOf('const releaseKaeruSelected=',start);
  assert.ok(start>=0&&end>start);
  assert.match(js,/releaseReaderRelations\.append\(this,e,t,\(id,revision,signal\)=>hd\(pd/);
  assert.ok(!js.includes('Источник пока не предоставляет темы'));
  assert.ok(!js.includes('утверждений · ${t} сфер'));
  const hooks=runInNewContext(js.slice(start,end)+'releaseReaderRelations',{document:{createElement:t=>new Element(t)}});
  const links=[];
  const reader={intent:1,sourceContext:{provider_id:'base'},scroll:{scrollTop:73},nodeAction:id=>()=>links.push([id,reader.pin.card.revision]),
    edgeAction:()=>()=>{},content:new Element('div')};
  function pin(id,revision,text){
    const body=new Element('article');
    reader.content=new Element('div');reader.content.append(body);
    return reader.pin={body,card:{id,revision,text,next_text_offset:null},request:new AbortController()};
  }
  const saved=pin('main','historical','а'.repeat(300));
  hooks.finish(reader,saved,false);
  assert.equal(saved.body.hidden,false);
  hooks.finish(reader,saved,true);
  assert.equal(saved.body.hidden,true);
  find(reader.content,x=>x.textContent==='Читать целиком')[0].emit('click');
  assert.equal(saved.body.hidden,false);
  assert.equal(saved.body.focused,true);
  const list=new Element('div');reader.content.append(list);
  const pending=[];
  hooks.append(reader,list,Array.from({length:9},(_,i)=>edge('main','p'+i)),
    (id,revision,signal)=>new Promise(resolve=>pending.push({id,revision,signal,resolve})));
  assert.equal(pending.length,0);
  const details=find(list,x=>x.tagName==='details')[0];
  details.open=true;details.emit('toggle');
  assert.equal(pending.length,3);
  assert.ok(pending.every(x=>x.revision==='historical'));
  pending[0].resolve({id:'p0',revision:'historical',text_offset:0,text:'<text>',next_text_offset:10});
  pending[1].resolve({id:'p1',revision:'different',text_offset:0,text:'Must never render'});
  await cycle();
  assert.equal(pending.length,5);
  assert.equal(find(list,x=>x.textContent==='Must never render').length,0);
  find(list,x=>x.textContent==='<text>…')[0].emit('click');
  assert.deepEqual(links,[['p0','historical']]);
  saved.request.abort();reader.intent++;
  const peer=pin('p0','historical','peer');
  pending[2].resolve({id:'p2',revision:'historical',text_offset:0,text:'stale'});
  await cycle();
  assert.equal(find(list,x=>x.textContent==='stale').length,0);
  hooks.finish(reader,peer,true);
  find(reader.content,x=>x.textContent==='Назад к предыдущей мысли')[0].emit('click');
  assert.deepEqual(links,[['p0','historical'],['main','historical']]);
  reader.scroll.scrollTop=0;reader.intent++;
  hooks.finish(reader,pin('main','historical','original'),true);
  assert.equal(reader.scroll.scrollTop,73);
});

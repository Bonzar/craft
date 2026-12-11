import './test_device_enrollment.mjs';
import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {runInNewContext} from 'node:vm';
import {versionableBundle} from './bundle.mjs';
const checkedOverlay=await readFile(new URL('./queue-dashboard.js',import.meta.url),'utf8');
const packed=await versionableBundle(new URL('.',import.meta.url).pathname);
const bundle=Object.entries(packed).find(([name])=>name.startsWith('assets/index-')&&name.endsWith('.js'))[1].toString();
const overlayStart=bundle.indexOf(checkedOverlay);
assert.notEqual(overlayStart,-1,'stock bundled Visual must contain the exact queue overlay');
assert.equal(bundle.indexOf(checkedOverlay,overlayStart+1),-1);
const script=bundle.slice(overlayStart,overlayStart+checkedOverlay.length);

function harness({stage='test',control=null,session={authenticated:true},prepare,put,standalone=false,sessionPolicy=null,processingPolicy=null,observe=false,clear=null,clearWrite,legacyClearToken,legacyClearTransport=false,nativeProcessing=false,sourceEpoch,startupPacked=false,limitsState,nodeCard,retryHandler}={}){
  class Element {
    constructor(tag=''){this.tag=tag;this.items=[];this.listeners={};this.open=false;this.dataset={};this.isConnected=true;}
    addEventListener(name,fn){this.listeners[name]=fn;}
    append(...nodes){this.items.push(...nodes);}
    replaceChildren(...nodes){this.items=nodes;}
    setAttribute(name,value){this[name]=value;}
    focus(){doc.activeElement=this;}
    remove(){this.isConnected=false;}
    close(){this.open=false;this.listeners.close();}
    showModal(){this.open=true;}
    querySelector(key){return mapping[key];}
  }
  const events=[],urls=[],writes=[],windowHandlers={};
  const panel=new Element('dialog'),status=new Element(),container=new Element();
  const launcher=new Element('button'),closer=new Element('button'),copyStatus=new Element();
  const controlPanel=new Element(), controlButton=new Element('button'), controlState=new Element(), controlFeedback=new Element();
  const sessionPanel=new Element('details'),sessionOptions=new Element(),sessionFeedback=new Element(),sessionSave=new Element('button');
  const itemFeedback=new Element(),removed=[];
  const sessionWrites=[];
  const mutations=[];
  const clearCalls=[];
  const clearDom=Object.fromEntries(['database-clear','clear-open','clear-instance','clear-confirmation',
    'clear-label','clear-typed','clear-commit','clear-cancel','clear-feedback'].map(k=>['#queue-'+k,new Element()]));

  const limitsCalls=[];
  const limitsDOM=limitsState?Object.fromEntries(['parallelism','parallelism-feedback','parallelism-save','limit-questions','limit-utterances','limit-links'].map(k=>['#queue-'+k,new Element()])):{};
  const retryDOM=Object.fromEntries(['batch-retry','batch-retry-id','batch-retry-preview','batch-retry-info','batch-retry-confirmation','batch-retry-typed','batch-retry-commit'].map(k=>['#queue-'+k,new Element()]));
  const mapping={...clearDom,...limitsDOM,...retryDOM,'#queue-item-feedback':itemFeedback,'#queue-session-policy':sessionPanel,'#queue-session-options':sessionOptions,'#queue-session-feedback':sessionFeedback,'#queue-session-save':sessionSave,'#queue-processing':controlPanel,'#queue-processing-toggle':controlButton,
    '#queue-processing-state':controlState,'#queue-processing-feedback':controlFeedback,'#visual-queue':panel,'#visual-queue-open':launcher,'.queue-meta':status,
    '.queue-items':container,'.queue-copy-status':copyStatus,'#visual-queue-close':closer};
  const doc={querySelector:k=>mapping[k],createElement:t=>new Element(t)};
  const longId='65d14fb3a09c427fb6c3f8f161d0036c8c9afa083';
  let scheduled,data=[{id:'source',status:'active',total:51,next_offset:50,items:[{id:longId,status:'ready',phase:'extract',position:1}]},
    {id:'interactive',status:'active',total:0,items:[]},{id:'maintenance',status:'paused',total:0,items:[]}];
  const text=e=>[e.textContent,...e.items.flatMap(text)].filter(Boolean).join(' ');
  const find=(e,p)=>p(e)?e:e.items.map(x=>find(x,p)).find(Boolean);
  const delay=()=>new Promise(resolve=>setImmediate(resolve));
  class EventSource {
    constructor(path,options){assert.equal(path,'/api/v1/events?channel=dashboard');assert.equal(options.withCredentials,true);this.listeners={};events.push(this);}
    addEventListener(event,callback){this.listeners[event]=callback;}
    close(){this.closed=true;}
  }
  let observed,targets;
  class IO{
    constructor(callback){observed=callback;targets=new Set();}
    observe(e){targets.add(e);}
    unobserve(e){targets.delete(e);}
    disconnect(){targets.clear();}
  }
  runInNewContext(script,{document:doc,EventSource,AbortController,URLSearchParams,location:{search:'?view=kaeru',reload(){}},...(startupPacked?{releaseFirstOwnerSnapshot(){}}:{}),...(observe?{IntersectionObserver:IO}:{}),addEventListener(name,fn){windowHandlers[name]=fn;},
    navigator:{clipboard:{writeText:async id=>writes.push(id)}},
    setInterval:fn=>{scheduled=fn;return 1;},clearInterval(){scheduled=null;},
    fetch:async (url,options)=>{
      assert.equal(options.credentials,'same-origin');assert.equal(options.redirect,'error');
      urls.push(url);
      if(url==='/api/v1/graph?mode=current&history=1'&&nodeCard)return Response.json({revision:'stock-history-revision'});
      if(url.startsWith('/api/v1/nodes/')&&nodeCard)return nodeCard(url);
      if(url.startsWith('/api/v1/processing/items/retry-batch'))return retryHandler(url,options);
      if(url.startsWith('/api/v1/processing/database/clear-v2')){
        const args=JSON.parse(options.body);
        clearCalls.push({url,args,method:options.method,csrf:options.headers['x-csrf-token']});
        assert.equal(url,'/api/v1/processing/database/clear-v2');
        if(clearWrite)return clearWrite();
        clear={...clear,revision:'b'.repeat(32)};
        data=data.map(q=>({...q,total:0,next_offset:null,items:[]}));
        return Response.json({stage,revision:clear.revision,cleared:true,capture_rearm:"waiting"});
      }
      if(url==='/api/v1/processing/items/source-preview/prepare'){
        assert.equal(options.method,'POST');return Response.json({stage,csrf_token:'123.'+'a'.repeat(64)});
      }
      if(url==='/api/v1/processing/items/source-preview'){
        assert.equal(options.method,'PUT');const body=JSON.parse(options.body);
        return Response.json({stage,queue_id:'source',item_id:body.item_id,source_role:'user',source_preview:'<script>текст</script>'});
      }
      if(url==='/api/v1/processing/items/remove/prepare'){
        assert.equal(options.method,'POST');
        return Response.json({stage,csrf_token:'123.'+'a'.repeat(64)});
      }
      if(url==='/api/v1/processing/items/remove'){
        assert.equal(options.method,'PUT');
        assert.equal(options.headers['x-csrf-token'],'123.'+'a'.repeat(64));
        const args=JSON.parse(options.body);removed.push(args);
        return Response.json({stage,queue_id:args.queue_id,item_id:args.item_id,removed:true,effect:args.queue_id==='source'?'source_and_queue':'queue_only'});
      }
      if(url==='/api/v1/processing/sessions/prepare'){
        assert.equal(options.method,'POST');
        if(JSON.parse(options.body).format==='parallelism-v1')
          return limitsState?Response.json({...limitsState,csrf_token:'123.'+'a'.repeat(64)}):Response.json({}, {status:404});
        if(JSON.parse(options.body).format==='policy-v1')
          return processingPolicy?Response.json({...processingPolicy,csrf_token:'123.'+'a'.repeat(64)}):Response.json({}, {status:404});
        return sessionPolicy?Response.json({...sessionPolicy,csrf_token:'123.'+'a'.repeat(64)}):Response.json({}, {status:404});
      }
      if(url==='/api/v1/processing/sessions'){
        const payload=JSON.parse(options.body);
        if(payload.limits&&limitsState){
          limitsCalls.push({payload,token:options.headers['x-csrf-token']});
          limitsState={...limitsState,revision:'f'.repeat(32),limits:payload.limits};
          return Response.json(limitsState);
        }
        sessionWrites.push({payload,token:options.headers['x-csrf-token']});
        if(payload.policy&&processingPolicy){
          processingPolicy={...processingPolicy,revision:'f'.repeat(32),policy:payload.policy};
          return Response.json(processingPolicy);
        }
        assert.equal(options.method,'PUT');
        sessionPolicy={...sessionPolicy,revision:'c'.repeat(32),selected_session_ids:payload.selected_session_ids};
        return Response.json(sessionPolicy);
      }
      if(url==='/api/v1/session')return Response.json(session);
      if(url==='/api/v1/processing/pause/prepare'){
        assert.equal(options.method,'POST');
        assert.equal(options.body,'{}');
        return prepare?prepare(control):Response.json({}, {status:404});
      }
      if(url==='/api/v1/processing/pause'){
        const payload=JSON.parse(options.body);
        mutations.push({method:options.method,token:options.headers['x-csrf-token'],payload});
        if(put)return put(payload);
        const next={stage,paused:payload.paused,revision:(payload.paused?'b':'c').repeat(32)};
        control={...next,can_change:control.can_change};
        return Response.json(next);
      }
      const offset=Number(url.split('offset=')[1]);
      return Response.json({stage,release_generation:'e'.repeat(64),owner_live_epoch:sourceEpoch,database_clear:clear,...(legacyClearToken===undefined?{}:{owner_database_clear_csrf:legacyClearToken}),capabilities:{standalone_pause:standalone,queue_processing_policy:nativeProcessing,standalone_queue_sessions:Boolean(sessionPolicy||processingPolicy||limitsState),owner_database_clear_post:clear?.can_clear===true,owner_database_clear_legacy_v1:legacyClearTransport},processing_control:control,release_version:'assertion-memory-v1.2.3',queues:offset===0?data:
        [{id:'source',status:'active',total:51,items:[{id:'second-page',status:'ready',phase:'extract',position:51}]}]});
    }});
  const signal=async()=>{events.at(-1).listeners.queue_changed();await delay();};
  return {limitNode:k=>limitsDOM['#queue-'+k],limitsCalls,clearNode:k=>clearDom['#queue-'+k],clearCalls,setClear:x=>{clear=x;},setLegacyClearToken:x=>{legacyClearToken=x;},doc, panel, status, container, launcher, closer, copyStatus, writes, events, urls, text, find, longId,
    retryDOM,controlPanel,controlButton,controlState,controlFeedback,mutations,sessionPanel,sessionOptions,sessionFeedback,sessionSave,sessionWrites,itemFeedback,removed,intersect:()=>observed([...targets].map(target=>({target,isIntersecting:true}))),timer:()=>scheduled,async ownerEvent(name,detail){windowHandlers['owner-live-'+name]({detail});await delay();},setData:x=>{data=x;},signal,async open(){launcher.listeners.click();await delay();},delay};
}

test('independent owner queue sits above canvas failure and below sign-in',async()=>{
  const [dashboard,graph,queueHtml]=await Promise.all([
    readFile(new URL('./queue-dashboard.css',import.meta.url),'utf8'),
    readFile(new URL('./frontend/web/src/style.css',import.meta.url),'utf8'),
    readFile(new URL('./queue-dashboard.html',import.meta.url),'utf8'),
  ]);
  const rule=(css,selector)=>css.slice(css.indexOf(selector+'{')+selector.length+1).split('}')[0];
  const layer=(css,selector)=>Number(rule(css,selector).match(/z-index:(\d+)/)?.[1]);
  assert.match(rule(graph,'.loading-overlay'),/pointer-events:auto/);
  assert.ok(layer(dashboard,'#visual-queue-open')>layer(graph,'.loading-overlay'));
  assert.ok(layer(dashboard,'#visual-queue-open')<layer(graph,'.login-overlay'));
  assert.match(dashboard,/body:has\(#login:not\(\[hidden\]\)\) #visual-queue-open\{display:none\}/);
  assert.match(queueHtml,/^<button id="visual-queue-open" /);
  // Dashboard harness has no canvas or Viewer; consumes only the owner session and queue API.
  const app=harness({stage:'test',standalone:true,session:{authenticated:true,csrf_token:csrf},
    control:{paused:false,revision:'a'.repeat(32),can_change:true},
    sessionPolicy:{stage:'test',revision:'b'.repeat(32),selected_session_ids:[],sessions:[]}});
  await app.open();await app.delay();
  assert.equal(app.panel.open,true);
  assert.equal(app.controlButton.hidden,false);
  assert.equal(app.sessionPanel.hidden,false);
  assert.equal(app.mutations.length,0);
});
test('full-screen modal has three labeled lanes, card chips and real positions',async()=>{
  const h=harness();
  assert.equal(h.urls.length,0);
  await h.open();
  assert.equal(h.panel.open,true);
  assert.equal(h.status.textContent,'TEST · База assertion-memory-v1.2.3');
  assert.deepEqual(Array.from(h.container.items,x=>x['aria-label']),['Вопросы','Реплики','Связи и пересчёт']);
  const row=h.find(h.container,e=>e.className==='queue-card');
  assert.equal(row.tag,'article');
  assert.match(h.text(row),/Ожидает № 1 Извлечение/);
  assert.match(h.text(h.container.items[2]),/Приостановлено Нет данных о задачах/);
  const summary=h.find(row,e=>e.tag==='summary');
  assert.doesNotMatch(summary.textContent,new RegExp(h.longId));
  assert.match(summary.textContent,/…/);
  const copy=h.find(row,e=>e.tag==='button');
  await copy.listeners.click();
  assert.deepEqual(h.writes,[h.longId]);
  assert.equal(h.copyStatus.textContent,'ID скопирован.');
  h.closer.listeners.click();
  assert.equal(h.panel.open,false);
  assert.equal(h.doc.activeElement,h.launcher);
  assert.equal(h.events[0].closed,true);
  assert.equal(h.timer(),null);
});

test('SSE reconciles persisted phases, preserves disclosure and focus, and clears stale position',async()=>{
  const h=harness();await h.open();
  const previous=h.find(h.container,e=>e.tag==='details');
  previous.open=true;
  previous.items[0].focus();
  h.setData([{id:'source',status:'active',total:1,items:[{id:h.longId,status:'running',phase:'partial_source',position:1}]},
    {id:'maintenance',status:'active',total:1,items:[{id:'y',status:'ready',phase:'consolidate',position:0}]}]);
  await h.signal();
  const now=h.find(h.container.items[1],e=>e.tag==='details');
  assert.equal(now.open,true);
  assert.equal(h.doc.activeElement,now.items[0]);
  assert.match(h.text(h.container),/В работе Частично сохранённый источник/);
  assert.match(h.text(h.container),/Поиск связей/);
  assert.doesNotMatch(h.text(h.container),/№/);
  h.setData([{id:'source',status:'active',total:0,items:[]}]);
  await h.signal();
  assert.match(h.text(h.container.items[1]),/Нет задач/);
  assert.doesNotMatch(h.text(h.container),new RegExp(h.longId));
});

test('paging one lane does not advance other lanes or reorder their cards',async()=>{
  const h=harness();await h.open();
  const more=h.find(h.container.items[1],e=>e.textContent==='Ещё задачи');
  more.listeners.click();
  await h.delay();
  assert.match(h.text(h.container.items[1]),/№ 51/);
  assert.match(h.text(h.container.items[2]),/Приостановлено/);
  assert.equal(h.urls.filter(url=>url.startsWith('/api/v1/capabilities')).length,3);
  assert.match(h.urls.at(-1),/offset=50$/);
  assert.ok(h.urls.filter(url=>!url.endsWith('/processing/sessions/prepare')).every(url=>url.startsWith('/api/v1/capabilities?queue_status=1')));
});


const original='a'.repeat(32), csrf='sample_csrf_for_synthetic_owner_only';
test('pause state can be read without CSRF but pseudo-session never enables mutation',async()=>{
  const h=harness({control:{paused:true,revision:original,can_change:true}});
  await h.open();
  assert.equal(h.controlPanel.hidden,false);
  assert.equal(h.controlState.textContent,'TEST · Обработка на паузе');
  assert.equal(h.controlButton.hidden,true);
  await h.controlButton.listeners.click();
  assert.deepEqual(h.mutations,[]);
  const unknown=harness({control:{paused:false,revision:'unproven',can_change:true},session:{authenticated:true,csrf_token:csrf}});
  await unknown.open();
  assert.equal(unknown.controlPanel.hidden,true);
  assert.deepEqual(unknown.urls.filter(url=>!url.endsWith('/processing/sessions/prepare')).length,1);
});

test('pause and resume set explicit stage and revision with current owner CSRF',async()=>{
  const h=harness({stage:'prod',control:{paused:false,revision:original,can_change:true},session:{authenticated:true,csrf_token:csrf}});
  await h.open();assert.equal(h.controlButton.hidden,false);
  await h.controlButton.listeners.click();await h.delay();
  assert.deepEqual(h.mutations,[{method:'PUT',token:csrf,payload:{stage:'prod',paused:true,expected_revision:original}}]);
  assert.equal(h.controlState.textContent,'PROD · Обработка на паузе');
  await h.controlButton.listeners.click();await h.delay();
  assert.deepEqual(h.mutations.at(-1).payload,{stage:'prod',paused:false,expected_revision:'b'.repeat(32)});
  assert.equal(h.controlState.textContent,'PROD · Обработка не на паузе');
  assert.match(h.text(h.container.items[0]),/Вопросы 0 Активна/);
});

test('conflict, async acceptance and foreign-stage replies are never rendered as success',async()=>{
  for(const rejected of [()=>Response.json({}, {status:409}),()=>Response.json({paused:true}, {status:202}),
    ()=>Response.json({stage:'prod',paused:true,revision:'b'.repeat(32)})]){
    const h=harness({control:{paused:false,revision:original,can_change:true},session:{authenticated:true,csrf_token:csrf},put:rejected});
    await h.open();await h.controlButton.listeners.click();await h.delay();
    assert.equal(h.mutations.length,1);
    assert.equal(h.controlState.textContent,'TEST · Обработка не на паузе');
    assert.doesNotMatch(h.controlFeedback.textContent,/Пауза включена/);
  }
});

test('native TEST button uses POST prepare and never the pseudo-session token',async()=>{
  const ncsrf='1650000000.'+'d'.repeat(64);
  const h=harness({standalone:true,control:{paused:false,revision:original,can_change:false},
    prepare:({paused,revision})=>Response.json({stage:'test',paused,revision,csrf_token:ncsrf})});
  await h.open();
  assert.equal(h.controlButton.hidden,false);
  assert.ok(!h.urls.includes('/api/v1/session'));
  await h.controlButton.listeners.click();
  await h.delay();
  assert.deepEqual(h.mutations,[{method:'PUT',token:ncsrf,payload:{stage:'test',paused:true,expected_revision:original}}]);
  assert.equal(h.controlState.textContent,'TEST · Обработка на паузе');
  await h.controlButton.listeners.click();
  await h.delay();
  assert.deepEqual(h.mutations.at(-1).payload,{stage:'test',paused:false,expected_revision:'b'.repeat(32)});
  assert.equal(h.controlState.textContent,'TEST · Обработка не на паузе');
});

test('native prepare does not grant control on foreign lane or mismatched revision',async()=>{
  const ncsrf='1650000000.'+'d'.repeat(64);
  const prepare=()=>Response.json({stage:'test',paused:false,revision:'e'.repeat(32),csrf_token:ncsrf});
  const control={paused:false,revision:original,can_change:false};
  const test=harness({standalone:true,control,prepare}), prod=harness({stage:'prod',control,prepare});
  await test.open();
  await prod.open();
  assert.equal(test.controlButton.hidden,true);
  assert.equal(prod.controlButton.hidden,true);
  assert.ok(!prod.urls.includes('/api/v1/processing/pause/prepare'));
  await test.controlButton.listeners.click();
  assert.equal(test.mutations.length,0);
});

test('standalone PROD pause requires capability and matching confirmed prepare',async()=>{
  const ncsrf='1650000000.'+'d'.repeat(64);
  const control={paused:false,revision:original,can_change:false};
  const prepare=({paused,revision})=>Response.json({stage:'prod',paused,revision,csrf_token:ncsrf});
  const good=harness({stage:'prod',standalone:true,control,prepare});
  const off=harness({stage:'prod',control,prepare});
  const foreign=harness({stage:'prod',standalone:true,control,
    prepare:()=>Response.json({stage:'test',paused:false,revision:original,csrf_token:ncsrf})});
  await Promise.all([good.open(),off.open(),foreign.open()]);
  assert.equal(good.controlButton.hidden,false);
  assert.equal(off.controlButton.hidden,true);
  assert.equal(foreign.controlButton.hidden,true);
  assert.ok(!off.urls.includes('/api/v1/processing/pause/prepare'));
  await good.controlButton.listeners.click();
  await good.delay();
  assert.deepEqual(good.mutations,[{method:'PUT',token:ncsrf,
    payload:{stage:'prod',paused:true,expected_revision:original}}]);
  assert.match(good.text(good.container.items[0]),/Вопросы 0 Активна/);
});


test('queue editor changes exact TEST scheduler selection and displays held reason',async()=>{
  const opt={standalone:true,sessionPolicy:{stage:'test',revision:'b'.repeat(32),selected_session_ids:[],sessions:[{id:'session-one',queued:2,eligible:true},{id:'unavailable',queued:0,eligible:false}]}};
  const h=harness(opt);h.setData([{id:'source',status:'active',total:1,items:[{id:'job',status:'ready',phase:'extract',hold_reason:'session_excluded',session_id:'session-one'}]}]);
  await h.open();await h.delay();
  assert.equal(h.sessionPanel.hidden,false);
  const box=h.sessionOptions.items[0].items[0];
  assert.equal(box.checked,false);
  assert.equal(h.sessionOptions.items[1].items[0].disabled,true);
  assert.match(h.text(h.container),/Сессия не выбрана для автообработки/);
  box.checked=true;box.listeners.change();
  assert.equal(h.sessionSave.disabled,false);
  await h.sessionSave.listeners.click();
  assert.equal(h.sessionWrites.length,1);
  assert.deepEqual(h.sessionWrites[0].payload,{stage:'test',selected_session_ids:['session-one'],expected_revision:'b'.repeat(32)});
  assert.equal(h.sessionWrites[0].token,'123.'+'a'.repeat(64));
  assert.equal(h.sessionFeedback.textContent,'Выбор сохранён.');
});

test('PROD dashboard does not try TEST scheduler management',async()=>{
  const h=harness({stage:'prod',standalone:true});await h.open();
  assert.equal(h.sessionPanel.hidden,true);
  assert.ok(!h.urls.some(url=>url.includes('/processing/sessions')));
});


test('PROD standalone prepares its own selection, preview and deletion without a separate feature flag',async()=>{
  const stage='prod',revision='b'.repeat(32);
  const h=harness({stage,standalone:true,sessionPolicy:{stage,revision,selected_session_ids:[],sessions:[{id:'same-lane',queued:1,eligible:true}]}});
  h.setData([{id:'source',status:'active',total:1,items:[{id:'job',status:'ready',phase:'extract',preview_revision:revision,remove_revision:revision}]}]);
  await h.open();
  const box=h.sessionOptions.items[0].items[0];box.checked=true;box.listeners.change();
  await h.sessionSave.listeners.click();
  assert.deepEqual(h.sessionWrites[0].payload,{stage,selected_session_ids:['same-lane'],expected_revision:revision});
  const action=label=>h.find(h.container,e=>e.tag==='button'&&e.textContent===label);
  await action('Показать текст реплики').listeners.click();
  assert.match(h.text(h.container),/<script>текст<\/script>/);
  action('Удалить реплику и задачу').listeners.click();
  await action('Подтвердить удаление').listeners.click();
  assert.deepEqual(h.removed,[{stage,queue_id:'source',item_id:'job',expected_revision:revision}]);
});

const ownerPolicy=()=>({stage:'test',revision:'b'.repeat(32),selected_session_ids:[],sessions:[]});

test('source plain excerpt and deletion require item-specific confirmation',async()=>{
  const h=harness({sessionPolicy:ownerPolicy()});h.setData([{id:'source',status:'active',total:2,items:[
    {id:'ordinary',status:'ready',phase:'extract',preview_revision:'c'.repeat(32),remove_revision:'a'.repeat(32)},
    {id:'running',status:'running',phase:'extract',remove_revision:'b'.repeat(32)}]}]);
  await h.open();
  const cards=h.container.items[1].items[2].items;
  const action=(card,label)=>h.find(card,e=>e.tag==='button'&&e.textContent===label);
  assert.ok(!h.urls.some(url=>url.includes('/source-preview')));
  await action(cards[0],'Показать текст реплики').listeners.click();
  assert.match(h.text(cards[0]),/Ты:.*<script>текст<\/script>/);
  await h.signal();
  assert.equal(h.urls.filter(url=>url.includes('/source-preview')).length,2);
  assert.equal(action(cards[1],'Удалить реплику и задачу'),undefined);
  assert.match(h.text(cards[1]),/обработка реплики уже началась/);
  assert.ok(cards[0].items.some(e=>e.tag!=='details'&&action(e,'Удалить реплику и задачу')));
  action(cards[0],'Удалить реплику и задачу').listeners.click();
  assert.equal(h.removed.length,0);
  action(cards[0],'Отмена').listeners.click();
  assert.equal(h.removed.length,0);
  action(cards[0],'Удалить реплику и задачу').listeners.click();
  await action(cards[0],'Подтвердить удаление').listeners.click();
  assert.deepEqual(h.removed,[{stage:'test',queue_id:'source',item_id:'ordinary',expected_revision:'a'.repeat(32)}]);
  assert.match(h.itemFeedback.textContent,/Исходный чат не изменён/);
});


test('maintenance removal confirms queue only and published source cannot be removed',async()=>{
  const h=harness({sessionPolicy:ownerPolicy()});h.setData([
    {id:'source',status:'active',total:1,items:[{id:'scoped',status:'ready',phase:'audit',remove_revision:'a'.repeat(32)}]},
    {id:'maintenance',status:'active',total:1,items:[{id:'maint',status:'ready',phase:'refresh',remove_revision:'b'.repeat(32)}]}]);
  await h.open();
  const action=(card,label)=>h.find(card,e=>e.tag==='button'&&e.textContent===label);
  assert.equal(action(h.container.items[1],'Удалить реплику и задачу'),undefined);
  action(h.container.items[2],'Удалить из очереди').listeners.click();
  assert.match(h.text(h.container.items[2]),/Удалить только задачу из очереди/);
  await action(h.container.items[2],'Подтвердить удаление').listeners.click();
  assert.deepEqual(h.removed,[{stage:'test',queue_id:'maintenance',item_id:'maint',expected_revision:'b'.repeat(32)}]);
  assert.match(h.itemFeedback.textContent,/Реплики и граф не изменены/);
});


test('viewport preview reads are serialized, capped and not repeated by refresh',async()=>{
  const h=harness({observe:true,sessionPolicy:ownerPolicy()});h.setData([{id:'source',status:'active',total:8,items:Array.from({length:8},(_,idx)=>({
    id:'job'+idx,status:'ready',phase:'extract',preview_revision:String(idx).repeat(32)
  }))}]);
  await h.open();
  assert.ok(!h.urls.some(url=>url.includes('/source-preview')));
  h.intersect();
  for(let i=0;i<10;i++)await h.delay();
  assert.equal(h.urls.filter(url=>url.endsWith('/source-preview')).length,6);
  await h.signal();
  h.intersect();
  await h.delay();
  assert.equal(h.urls.filter(url=>url.endsWith('/source-preview')).length,6);
  const extra=h.find(h.container,e=>e.textContent==='Показать текст реплики');
  await extra.listeners.click();
  assert.equal(h.urls.filter(url=>url.endsWith('/source-preview')).length,7);
});

test('no session capability means no probe and no item controls', async()=>{
 const h=harness({observe:true});
 h.setData([{id:'source',status:'active',total:1,items:[{id:'x',status:'ready',phase:'extract',remove_revision:'b'.repeat(32),preview_revision:'c'.repeat(32)}]}]);
 await h.open();await h.signal();
 assert.equal(h.urls.filter(x=>x.endsWith('/processing/sessions/prepare')).length,0);
 assert.equal(h.sessionPanel.hidden,true);
 assert.doesNotMatch(h.text(h.container),/Удалить реплику|Показать текст/);
});

for(const stage of ['test','prod'])test(stage+' shows one source batch card with ordered, individually protected previews',async()=>{
  const h=harness({stage,capabilities:{standalone_pause:true,standalone_queue_sessions:true},
    sessionPolicy:{stage,revision:'b'.repeat(32),selected_session_ids:[],sessions:[]}});
  h.setData([{id:'source',status:'active',total:1,source_count:2,items:[
    {id:'batch:'+'c'.repeat(64),status:'ready',phase:'extract',position:1,member_count:2,
     members:[{id:'first',preview_revision:'d'.repeat(32)},{id:'second',preview_revision:'e'.repeat(32)}]}]}]);
  await h.open();
  const cards=h.container.items[1].items[2].items;
  assert.equal(cards.length,1);
  assert.match(h.text(cards[0]),/Пакет реплик · 2/);
  assert.match(h.text(h.container),/Реплик: 2/);
  assert.doesNotMatch(h.text(cards[0]),/Удалить/);
  const members=h.find(cards[0],e=>e.tag==='ol').items;
  assert.equal(members.length,2);
  for(const entry of members){
    await h.find(entry,e=>e.tag==='button').listeners.click();
    assert.match(h.text(entry),/Ты:.*<script>текст<\/script>/);
  }
  assert.equal(h.urls.filter(x=>x.includes('/source-preview')).length,4);
});

for(const stage of ['test','prod'])test(stage+' saves an owner processing policy with all/exclusion/date and then include selection',async()=>{
  const h=harness({stage,standalone:true,control:{paused:false,revision:'b'.repeat(32),can_change:true},
    processingPolicy:{stage,revision:'b'.repeat(32),policy:{mode:'all',included_session_ids:[],
      excluded_session_ids:[],added_from:null,added_through:null},sessions:[{id:'native',eligible:true,queued:2}]}});
  await h.open();
  assert.equal(h.sessionPanel.hidden,false);
  assert.match(h.text(h.sessionOptions),/Все сессии, кроме исключённых/);
  const row=h.find(h.sessionOptions,e=>e.type==='checkbox');
  row.checked=true;row.listeners.change();
  const [from,through]=h.sessionOptions.items[0].items.slice(1).map(e=>e.items[0]);
  from.value='2026-11-26';from.listeners.change();
  through.value='2026-11-25';through.listeners.change();
  assert.equal(h.sessionSave.disabled,true);
  through.value='2026-11-26';through.listeners.change();
  assert.equal(h.sessionSave.disabled,false);
  await h.sessionSave.listeners.click();
  assert.deepEqual(h.sessionWrites[0].payload,{stage,expected_revision:'b'.repeat(32),
    policy:{mode:'all',included_session_ids:[],excluded_session_ids:['native'],
      added_from:'2026-11-26T00:00:00Z',added_through:'2026-11-26T23:59:59.999999Z'}});
  const mode=h.find(h.sessionOptions,e=>e.tag==='select');
  mode.value='include';mode.listeners.change();
  const include=h.find(h.sessionOptions,e=>e.type==='checkbox');
  include.checked=true;include.listeners.change();
  await h.sessionSave.listeners.click();
  assert.deepEqual(h.sessionWrites[1].payload.policy.included_session_ids,['native']);
  assert.deepEqual(h.sessionWrites[1].payload.policy.excluded_session_ids,[]);
});

for(const stage of ['test','prod'])test(stage+' clear sends one owner-CSRF POST after explicit confirmation only',async()=>{
  const token='owner_session_'+'a'.repeat(32);
  const phrase='ОЧИСТИТЬ '+stage.toUpperCase();
  const h=harness({stage,session:{authenticated:true,csrf_token:token},clear:{can_clear:true}});
  await h.open();
  const get=h.clearNode;
  assert.equal(get('clear-open').disabled,false);
  assert.match(get('clear-instance').textContent,new RegExp(stage.toUpperCase()));
  get('clear-open').listeners.click();
  assert.equal(h.doc.activeElement,get('clear-typed'));
  assert.deepEqual(h.clearCalls,[]);
  get('clear-typed').value='ОЧИСТИТЬ НЕ ТО';
  await get('clear-commit').listeners.click();
  get('clear-cancel').listeners.click();
  assert.deepEqual(h.clearCalls,[]);
  get('clear-open').listeners.click();
  get('clear-typed').value=phrase;
  await get('clear-commit').listeners.click();
  assert.deepEqual(h.clearCalls,[{url:'/api/v1/processing/database/clear-v2',method:'POST',args:{confirmation:phrase},csrf:token}]);
  assert.match(get('clear-feedback').textContent,/очищена/);
});

test('legacy PROD owner queue authorizes one protected PUT without relying on bare Graph session',async()=>{
  const token='123.'+'a'.repeat(64), refreshed='124.'+'b'.repeat(64);
  const h=harness({stage:'prod',session:{authenticated:true},clear:{can_clear:true},legacyClearToken:token,legacyClearTransport:true});
  await h.open();
  const get=h.clearNode;
  get('clear-open').listeners.click();
  h.setLegacyClearToken(refreshed);
  await h.signal();
  get('clear-typed').value='ОЧИСТИТЬ PROD';
  await get('clear-commit').listeners.click();
  assert.deepEqual(h.clearCalls,[{url:'/api/v1/processing/database/clear-v2',method:'PUT',
    args:{confirmation:'ОЧИСТИТЬ PROD'},csrf:refreshed}]);
  assert.ok(!h.urls.includes('/api/v1/session'));
});

test('legacy queue ticket without an explicit clear transport capability never authorizes a write',async()=>{
  for(const [stage,clear,legacyClearToken] of [
    ['test',{can_clear:true},'123.'+'a'.repeat(64)],
    ['prod',{can_clear:true},'wrong token'],
    ['prod',{can_clear:false},'123.'+'a'.repeat(64)],
  ]){
    const h=harness({stage,clear,legacyClearToken});
    await h.open();
    const get=h.clearNode;
    assert.equal(get('clear-open').disabled,true);
    get('clear-open').listeners.click();
    await get('clear-commit').listeners.click();
    assert.deepEqual(h.clearCalls,[]);
  }
});

test('absent owner/session or withdrawn capability cannot write; uncertain POST is not retried',async()=>{
  const inactive=harness({session:{authenticated:false},clear:{can_clear:true}});
  await inactive.open();
  inactive.clearNode('clear-open').listeners.click();
  inactive.clearNode('clear-typed').value='ОЧИСТИТЬ TEST';
  await inactive.clearNode('clear-commit').listeners.click();
  assert.deepEqual(inactive.clearCalls,[]);
  const token='owner_session_'+'a'.repeat(32);
  const h=harness({session:{authenticated:true,csrf_token:token},clear:{can_clear:true},clearWrite:()=>Response.json({}, {status:503})});
  await h.open();
  const get=h.clearNode;
  get('clear-open').listeners.click();
  h.setClear({can_clear:false});await h.signal();
  assert.equal(get('clear-confirmation').hidden,true);
  assert.deepEqual(h.clearCalls,[]);
  h.setClear({can_clear:true});await h.signal();
  get('clear-open').listeners.click();
  get('clear-typed').value='ОЧИСТИТЬ TEST';
  await get('clear-commit').listeners.click();
  assert.equal(h.clearCalls.length,1);
  assert.match(get('clear-feedback').textContent,/не подтверждён/);
});

test('clear distinguishes proved pre-write rejection from an unconfirmed result without retry',async()=>{
  const scenarios=[
    ['prod',403,{error:'clear_confirmation_expired'},/Подтверждение истекло.*не выполнялась/],
    ['prod',503,{error:'clear_unavailable_before_write'},/недоступна.*не дошёл/],
    ['prod',409,{error:'database_clear_state_changed'},/База занята.*не выполнена/],
    ['prod',503,{},/Результат очистки не подтверждён/],
    ['prod',403,{error:'unknown'},/Результат очистки не подтверждён/],
    ['test',403,{error:{code:'csrf_denied'}},/Подтверждение отклонено.*не выполнялась/],
  ];
  for(const [stage,status,response,text] of scenarios){
    const method=stage==='prod'?'PUT':'POST';
    const phrase='ОЧИСТИТЬ '+stage.toUpperCase();
    const token=method==='PUT'?'123.'+'a'.repeat(64):'a'.repeat(64);
    const h=harness({stage,clear:{can_clear:true},session:{authenticated:true,csrf_token:token},
      ...(method==='PUT'?{legacyClearToken:token,legacyClearTransport:true}:{}),
      clearWrite:()=>Response.json(response,{status}),
    });
    await h.open();
    const get=h.clearNode;
    get('clear-open').listeners.click();
    get('clear-typed').value=phrase;
    await get('clear-commit').listeners.click();
    assert.match(get('clear-feedback').textContent,text);
    assert.deepEqual(h.clearCalls,[{url:'/api/v1/processing/database/clear-v2',method,
      args:{confirmation:phrase},csrf:token}]);
  }
});

test('unadvertised clear stays hidden; capture resumes only when separately acknowledged',async()=>{
  const old=harness();
  await old.open();
  assert.equal(old.clearNode('clear-open').disabled,true);
  assert.deepEqual(old.clearCalls,[]);
  const h=harness({clear:{can_clear:true,capture_rearm:'waiting'}});
  await h.open();
  assert.match(h.clearNode('clear-instance').textContent,/Ожидаем повторного подтверждения/);
  h.setClear({can_clear:true,capture_rearm:'confirmed'});await h.signal();
  assert.match(h.clearNode('clear-instance').textContent,/Получено подтверждение/);
  assert.deepEqual(h.clearCalls,[]);
});

test('initial authoritative stream primes the queue, push changes update it with no poll',async()=>{
  const epoch='a'.repeat(64), q=harness({sourceEpoch:epoch});
  const reads=()=>q.urls.filter(x=>x.includes('queue_status=1')).length;
  assert.equal(reads(),0);
  await q.ownerEvent('snapshot',{epoch,queue:true});
  assert.equal(reads(),1);
  await q.ownerEvent('connection','live');
  await q.open();assert.equal(reads(),1);assert.equal(q.events.length,0);
  q.timer()();await q.delay();assert.equal(reads(),1);
  q.setData([{id:'source',status:'active',total:1,items:[{id:'new-stream-row',status:'ready',phase:'extract',position:1}]}]);
  await q.ownerEvent('snapshot',{epoch,queue:true});
  assert.equal(reads(),2);assert.match(q.text(q.container),/new-stream-row/);
  await q.ownerEvent('invalidate');assert.doesNotMatch(q.text(q.container),/new-stream-row/);
});

test('early packed queue loads owner REST without graph hello and does not open a competing stream',async()=>{
  const epoch='a'.repeat(64);
  const q=harness({sourceEpoch:epoch,startupPacked:true});
  const count=(u)=>u.urls.filter(x=>x.includes('queue_status=1')).length;
  await q.open();
  assert.equal(count(q),1);assert.equal(q.events.length,0);
  await q.ownerEvent('startup');await q.ownerEvent('connection','connecting');
  await q.ownerEvent('connection','registered');
  assert.equal(count(q),1);assert.equal(q.events.length,0);
  await q.ownerEvent('snapshot',{epoch,queue:true});
  assert.equal(count(q),2);assert.equal(q.events.length,0);
  q.timer()();await q.delay();assert.equal(count(q),2);

  const offline=harness({startupPacked:true});
  await offline.open();
  assert.equal(count(offline),1);assert.equal(offline.events.length,0);
  await offline.ownerEvent('offline');
  assert.equal(count(offline),2);assert.equal(offline.events.length,1);
});

test('packed and native Graph load a validated owner snapshot without waiting for Live registration',async()=>{
  const {ownerLiveMethods}=await import('./visual-overlay.mjs');
  const {firstOwnerSnapshot}=await import('./frontend/web/src/owner-live-controller.mjs');
  const native=await readFile(new URL('./frontend/web/src/main.ts',import.meta.url),'utf8');
  for(const [source,first,next,ownerBoot,ownerStop,ownerScene,ownerOpen] of [
    [ownerLiveMethods,'bootstrapReleaseOwnerGraph(){','\nstopReleaseOwnerLive()', 'bootstrapReleaseOwnerGraph','stopReleaseOwnerLive','ensureReleaseScene','startReleaseOwnerLive'],
    [native,'private async bootstrapOwnerGraph():Promise<void>{','\n  private startDirectOwnerLive', 'bootstrapOwnerGraph','stopOwnerLive','ensureLiveScene','startDirectOwnerLive'],
  ]){
    const start=source.indexOf(first), end=source.indexOf(next,start);
    assert.ok(start>=0&&end>start);
    const body=source.slice(start+first.length,end).trimEnd().slice(0,-1);
    const boot=runInNewContext('(async function(){'+body+'})',{firstOwnerSnapshot,releaseFirstOwnerSnapshot:firstOwnerSnapshot,window:{dispatchEvent(){}},dispatchEvent(){},CustomEvent:class{}});
    const calls=[];
    const app={authenticated:true,[ownerStop](){calls.push('stop');},[ownerOpen](){assert.fail('Live must follow, not gate, the first accepted snapshot');},
      [ownerScene](){calls.push('scene');},setConnection(){calls.push('snapshot badge');},
      async loadGraph(){calls.push('snapshot');}};
    await boot.call(app);
    assert.deepEqual(calls,['stop','snapshot badge','scene','snapshot'],ownerBoot);
  }
});

for(const stage of ['test','prod'])test(stage+' owner UI respects explicit native capabilities',async()=>{
  const h=harness({stage,nativeProcessing:true});
  await h.open();
  assert.equal(h.urls.filter(x=>x.endsWith('/processing/sessions/prepare')).length,1);
});

for(const stage of ['test','prod']) test(stage+' capacity can be changed live above and below 50',async()=>{
  const app=harness({stage,limitsState:{stage,revision:'b'.repeat(32),
    limits:{questions:50,utterances:50,links:50},maximums:null}});
  await app.open();await app.delay();
  assert.equal(app.limitNode('parallelism').hidden,false);
  const chosen={questions:75,utterances:12,links:100};
  const save=app.limitNode('parallelism-save');
  for(const [key,value] of Object.entries(chosen)){
    const node=app.limitNode('limit-'+key);
    assert.equal(node.max,'');
    assert.equal(node.value,'50');
    assert.equal(node.disabled,false);
    node.value=String(value);node.listeners.input();
  }
  app.limitNode('limit-links').value='0';app.limitNode('limit-links').listeners.input();
  assert.equal(save.disabled,true);
  app.limitNode('limit-links').value='100';app.limitNode('limit-links').listeners.input();
  assert.equal(save.disabled,false);
  await save.listeners.click();
  assert.deepEqual(app.limitsCalls,[{payload:{stage,expected_revision:'b'.repeat(32),
    limits:chosen},token:'123.'+'a'.repeat(64)}]);
  assert.equal(app.limitNode('parallelism-feedback').textContent,'Лимиты сохранены.');
  assert.equal(save.disabled,true);
});

test('owner edits concurrency independently for each queue',async()=>{
  const app=harness({limitsState:{stage:'test',revision:'b'.repeat(32),
    limits:{questions:4,utterances:2,links:1},maximums:{questions:8,utterances:4,links:4}}});
  await app.open();await app.delay();
  const panel=app.limitNode('parallelism'), questions=app.limitNode('limit-questions');
  const save=app.limitNode('parallelism-save');
  assert.equal(panel.hidden,false);
  assert.equal(questions.value,'4');
  assert.equal(questions.max,'8');
  questions.value='9';questions.listeners.input();assert.equal(save.disabled,true);
  questions.value='3';questions.listeners.input();assert.equal(save.disabled,false);
  await save.listeners.click();
  assert.deepEqual(app.limitsCalls,[{payload:{stage:'test',expected_revision:'b'.repeat(32),
    limits:{questions:3,utterances:2,links:1}},token:'123.'+'a'.repeat(64)}]);
  assert.equal(app.limitNode('parallelism-feedback').textContent,'Лимиты сохранены.');
  assert.equal(save.disabled,true);
});

test('queue shows exact question and opens only exact authorized version in Kaeru mode',async()=>{
  const id='thought-version:ordinary%2Ffact:2';
  const h=harness({nodeCard:async url=>{
    assert.equal(url,'/api/v1/nodes/'+encodeURIComponent(id)+'?revision=stock-history-revision&offset=0&limit=240');
    return Response.json({id,revision:'stock-history-revision',text_offset:0,text:'<em>Historical thought</em>'});
  }});
  h.setData([{id:'interactive',status:'active',total:2,items:[
      {id:'manual',status:'ready',phase:'query',question_text:'<b>Direct question?</b>'},
      {id:'generated',status:'ready',phase:'query',question_text:'Question from thought?',thought_node_id:id}
    ]},{id:'maintenance',status:'active',total:2,items:['consolidate','refresh'].map(phase=>(
      {id:phase,status:'ready',phase,thought_node_id:id}))}]);
  await h.open();
  const card=(r,id)=>h.find(r,e=>e.tag==='article'&&h.text(e).includes(id));
  const manual=card(h.container,'Direct question?');
  assert.equal(h.find(manual,e=>e.textContent==='<b>Direct question?</b>').tag,'p');
  assert.equal(h.find(manual,e=>e.textContent==='Исходная мысль'),undefined);
  for(const item of [card(h.container,'Question from thought?'),card(h.container,'Поиск связей'),card(h.container,'Перепроверка вывода')]){
    const action=h.find(item,e=>['Исходная мысль','Мысль задачи'].includes(e.textContent));
    await action.listeners.click();
  }
  assert.ok(h.find(h.container,e=>e.textContent==='<em>Historical thought</em>'));
  for(const text of ['Исходная мысль · открыть','Мысль задачи · открыть']){
    const link=h.find(h.container,e=>e.tag==='a'&&e.textContent===text);
    const params=new URLSearchParams(link.href);
    assert.equal(params.get('id'),id);
    assert.equal(params.get('view'),'kaeru');
    assert.equal(params.get('history'),'1');
  }
});

test('queue never links denied, missing or mismatched graph cards',async()=>{
  for(const failed of [new Response('',{status:401}),new Response('',{status:404}),
                      Response.json({id:'thought-version:t:3',revision:'stock-history-revision',text_offset:0,text:'Late sibling'})]){
    const h=harness({nodeCard:async()=>failed});
    h.setData([{id:'maintenance',status:'active',total:1,
      items:[{id:'job',status:'ready',phase:'refresh',thought_node_id:'thought-version:t:2'}]}]);
    await h.open();
    await h.find(h.container,e=>e.textContent==='Мысль задачи').listeners.click();
    assert.ok(h.find(h.container,e=>e.textContent==='Мысль недоступна'));
    assert.equal(h.find(h.container,e=>e.tag==='a'),undefined);
    assert.equal(h.find(h.container,e=>e.textContent==='Late sibling'),undefined);
  }
});

test('an in-flight queue thought cannot enter detached or closed cards',async()=>{
  let reply,started;
  const pending=new Promise(resolve=>{started=resolve});
  const h=harness({nodeCard:()=>new Promise(resolve=>{reply=resolve;started();})});
  h.setData([{id:'maintenance',status:'active',total:1,
    items:[{id:'job',status:'ready',phase:'refresh',thought_node_id:'thought-version:t:2'}]}]);
  await h.open();
  const task=h.find(h.container,e=>e.textContent==='Мысль задачи').listeners.click();
  await pending;
  h.panel.close();
  reply(Response.json({id:'thought-version:t:2',revision:'stock-history-revision',text_offset:0,text:'Previously visible'}));
  await task;
  assert.equal(h.find(h.container,e=>e.textContent==='Previously visible'),undefined);
  assert.equal(h.find(h.container,e=>e.tag==='a'),undefined);
});

test('visible queue thought previews reuse the global bounded auto-preview budget',async()=>{
  let opened=0;
  const h=harness({observe:true,nodeCard:async url=>{
    opened++;
    const id=decodeURIComponent(url.split('?')[0].split('/').at(-1));
    return Response.json({id,revision:'stock-history-revision',text_offset:0,text:'Synthetic thought'});
  }});
  h.setData([{id:'maintenance',status:'active',total:9,items:Array.from({length:9},(_,i)=>(
    {id:'job'+i,status:'ready',phase:'refresh',thought_node_id:'thought-version:t'+i+':2'}))}]);
  await h.open();
  h.intersect();await h.delay();
  assert.equal(opened,6);
});

const fixtureRetryId='a'.repeat(64), fixtureRevision='b'.repeat(32), fixtureGeneration='c'.repeat(32);
const fixtureRetryPhrase='ПОВТОРИТЬ TEST С НЕИЗВЕСТНОЙ ФАЗОЙ';
const retryProof={stage:'test',batch_id:fixtureRetryId,reason:'batch_ModelError',expected_members:4,
  generation:fixtureGeneration,revision:fixtureRevision,legacy_ack_required:true,outcome_proof:'legacy_phase_unknown'};
function retryHarness(retryHandler, extra={}){
  return harness({sourceEpoch:'test-owner-epoch',standalone:true,nativeProcessing:true,
    control:{paused:true,revision:fixtureRevision,can_change:false},retryHandler,
    prepare:c=>Response.json({...c,stage:'test',csrf_token:'123.'+'a'.repeat(64)}),...extra});
}
async function beginRetry(h){
  await h.open();
  const get=k=>h.retryDOM['#queue-batch-retry'+(k?'-'+k:'')];
  const id=get('id');id.value=fixtureRetryId;id.listeners.input();
  await get('preview').listeners.click();
  return get;
}
test('TEST owner retries only the exact requested batch with renewed proof; never resumes',async()=>{
  const calls=[];
  const h=retryHarness((url,opts)=>{
    calls.push([url,opts.method,JSON.parse(opts.body),opts.headers['x-csrf-token']]);
    return Response.json(opts.method==='POST'?{...retryProof,csrf_token:'123.'+'a'.repeat(64)}:
      {...retryProof,requeued:true,paused:true});
  });
  const get=await beginRetry(h);
  assert.equal(get('').hidden,false);
  assert.match(get('info').textContent,/исходных реплик: 4/);
  assert.match(get('info').textContent,/Фаза предыдущего вызова неизвестна/);
  await get('commit').listeners.click();
  assert.equal(calls.length,1);
  get('typed').value=fixtureRetryPhrase;get('typed').listeners.input();
  await get('commit').listeners.click();
  assert.equal(calls.length,3);
  assert.deepEqual(calls[2].slice(1),['PUT',{stage:'test',batch_id:fixtureRetryId,
    expected_revision:fixtureRevision,confirmation:fixtureRetryPhrase},'123.'+'a'.repeat(64)]);
  assert.match(get('info').textContent,/остаётся на паузе/);
  assert.equal(h.mutations.length,0);
  await get('commit').listeners.click();
  assert.equal(calls.length,3);
});
for(const kind of ['wrong_scope','missing_owner','old_base','changed_generation','unknown_commit'])test('retry fails closed: '+kind,async()=>{
  let count=0, commits=0;
  const h=retryHarness((_url,opts)=>{
    count++;
    if(opts.method==='PUT'){commits++;throw Error('network failure after send');}
    if(kind==='old_base')return new Response('',{status:404});
    return Response.json({...retryProof,csrf_token:'123.'+'a'.repeat(64),
      ...(kind==='changed_generation'&&count===2?{generation:'e'.repeat(32)}:{})});
  },kind==='wrong_scope'?{stage:'prod'}:kind==='missing_owner'?{prepare:()=>new Response('',{status:403})}:{});
  const get=await beginRetry(h);
  get('typed').value=fixtureRetryPhrase;get('typed').listeners.input();
  await get('commit').listeners.click();
  await get('commit').listeners.click();
  assert.equal(commits,kind==='unknown_commit'?1:0);
  assert.equal(h.mutations.length,0);
  if(['wrong_scope','missing_owner'].includes(kind))assert.equal(count,0);
  if(kind==='old_base')assert.match(get('info').textContent,/Повтор недоступен/);
  if(kind==='unknown_commit'){
    assert.match(get('info').textContent,/не отправляйте команду повторно/);
    await get('preview').listeners.click();
    get('typed').value=fixtureRetryPhrase;get('typed').listeners.input();
    assert.equal(get('commit').disabled,true);
    await get('commit').listeners.click();
    assert.equal(commits,1);
  }
});
test('precise policy preserves microseconds, rejects reversed range, and restores by revision via an explicit action',async()=>{
  const stage='test';
  const all={mode:'all',included_session_ids:[],excluded_session_ids:[],added_from:null,added_through:null};
  const h=retryHarness(undefined,{processingPolicy:{stage,revision:fixtureRevision,policy:all,
    sessions:[{id:'native',eligible:true,queued:2}]}});
  await h.open();
  const advanced=()=>h.find(h.sessionOptions,e=>e.tag==='details');
  const [from,to]=advanced().items.slice(1,3).map(l=>l.items[0]);
  from.value='2026-12-11T15:05:51.100905+00:00';from.listeners.input();
  to.value='2026-12-11T15:05:51.100901Z';to.listeners.input();
  assert.equal(h.sessionSave.disabled,true);
  to.value='2026-12-11T15:05:51.100910Z';to.listeners.input();
  assert.equal(h.sessionSave.disabled,false);
  await h.sessionSave.listeners.click();
  assert.deepEqual(h.sessionWrites[0].payload.policy,{...all,added_from:'2026-12-11T15:05:51.100905Z',
    added_through:'2026-12-11T15:05:51.100910Z'});
  h.find(advanced(),e=>e.tag==='button').listeners.click();
  assert.equal(h.sessionWrites.length,1);
  assert.match(h.sessionFeedback.textContent,/уже начатые задачи завершились/);
  await h.sessionSave.listeners.click();
  assert.deepEqual(h.sessionWrites[1].payload,{stage,expected_revision:'f'.repeat(32),policy:all});
  assert.equal(h.mutations.length,0);
});

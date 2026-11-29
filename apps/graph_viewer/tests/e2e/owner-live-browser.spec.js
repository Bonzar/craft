import {test as baseTest,expect,chromium} from '@playwright/test';
import {readFileSync,realpathSync,mkdtempSync,rmSync,existsSync} from 'node:fs';
import {createHash,X509Certificate} from 'node:crypto';
import {once} from 'node:events';
import {join} from 'node:path';
import {execFileSync,spawn} from 'node:child_process';
import {setTimeout as delay} from 'node:timers/promises';

const test=baseTest.extend({
  nativeBrowser:async({},use,testInfo)=>{
    const dir=realpathSync(process.env.GRAPH_BROWSER_FIXTURE);
    const cert=new X509Certificate(readFileSync(join(dir,'cert')));
    const key=createHash('sha256').update(cert.publicKey.export({type:'spki',format:'der'})).digest('base64');
    let browser,chrome,profile,exited,endpoint;
    async function stop(){
      if(!chrome)return;
      if(chrome.exitCode===null&&chrome.signalCode===null)chrome.kill('SIGTERM');
      await Promise.race([exited,delay(3000)]);
      if(chrome.exitCode===null&&chrome.signalCode===null)chrome.kill('SIGKILL');
      await Promise.race([exited,delay(1000)]);
      if(chrome.exitCode===null&&chrome.signalCode===null)throw new Error('Chrome fixture did not stop');
      rmSync(profile,{recursive:true,force:true});
      chrome=null;
    }
    try{
      // Retry only an unattached browser bootstrap, never a test assertion.
      for(let launch=0;launch<2&&!endpoint;launch++){
        profile=mkdtempSync(join(dir,'chrome-'));
        // The normal Chrome sandbox remains on; trust only fixture-local TLS.
        chrome=spawn('/opt/google/chrome/chrome',[
          '--no-first-run','--no-default-browser-check','--disable-background-networking',
          '--disable-component-update','--disable-default-apps','--disable-sync',
          '--user-data-dir='+profile,'--remote-debugging-address=127.0.0.1','--remote-debugging-port=0',
          '--ignore-certificate-errors-spki-list='+key,
          '--use-gl=angle','--use-angle=swiftshader','--enable-unsafe-swiftshader','about:blank',
        ],{stdio:'ignore'});
        exited=once(chrome,'exit').catch(()=>{});
        for(let attempt=0;attempt<100&&!endpoint;attempt++){
          if(chrome.exitCode!==null||chrome.signalCode!==null)break;
          try{
            const [port,path]=readFileSync(join(profile,'DevToolsActivePort'),'utf8').split('\n');
            if(/^[0-9]{4,5}$/.test(port)&&+port<=65535&&/^\/devtools\/browser\/[a-f0-9-]+$/i.test(path))
              endpoint='ws://127.0.0.1:'+port+path;
          }catch{}
          if(!endpoint)await delay(100);
        }
        if(!endpoint)await stop();
      }
      expect(endpoint,'Sandboxed system Chrome must open an ephemeral loopback DevTools socket').toBeTruthy();
      // Do not let Playwright continuously emulate focus for these real tabs.
      browser=await chromium.connectOverCDP(endpoint,{noDefaults:true,timeout:8000});
      const [context]=browser.contexts(),[page]=context.pages();
      expect(page).toBeTruthy();
      // Existing browser tests continue to exercise deployed old-Base
      // compatibility. The poll journey below uses the ordinary unmodified
      // capabilities response from the exact current Base.
      if(!testInfo.title.startsWith('owner poll'))await page.addInitScript(()=>{
        const fetchOriginal=window.fetch;
        window.fetch=async function(input,...args){
          const url=new URL(input instanceof Request?input.url:input,location.href);
          const reply=await fetchOriginal.call(this,input,...args);
          if(url.origin!==location.origin||url.pathname!=='/api/v1/capabilities'||url.search||!reply.ok)
            return reply;
          const value=await reply.clone().json();
          delete value.owner_graph_poll_v1;
          const headers=new Headers(reply.headers);
          headers.delete('content-length');headers.delete('content-encoding');
          return new Response(JSON.stringify(value),{status:reply.status,headers});
        };
      });
      await use({context,page});
    }finally{
      try{await browser?.close();}finally{await stop();}
    }
  }
});
test('authenticated warm cache then exact graph delta on one SSE, with no camera or geometry jump',async({nativeBrowser:{context,page}})=>{
  const base=realpathSync(process.env.GRAPH_BROWSER_FIXTURE);
  const port=Number(readFileSync(join(base,'fixture-port'),'utf8'));
  expect(Number.isInteger(port)&&port>1024&&port<65536).toBe(true);
  const origin='https://127.0.0.1:'+port, db=realpathSync(join(base,'fixture.sqlite3'));
  expect(db).toBe(join(base,'fixture.sqlite3'));
  await context.route('**/*',r=>{
    const u=new URL(r.request().url());
    return u.origin===origin||['about:','blob:','data:'].includes(u.protocol)?r.continue():r.abort();
  });
  await page.addInitScript(()=>{
    const fetchOriginal=window.fetch;
    const postWorker=Worker.prototype.postMessage;
    Worker.prototype.postMessage=function(message,...args){
      if(window.__qaRejectNextDelta&&message?.kind==='load-patch'&&message.patch?.upsert_nodes?.length){
        window.__qaRejectNextDelta=false;
        window.__qaRejectedDeltas=(window.__qaRejectedDeltas??0)+1;
        throw new Error('Synthetic fixture: one worker patch rejected');
      }
      return postWorker.call(this,message,...args);
    };
    window.__fixtureDocument=crypto.randomUUID();
    window.__fixtureFrames=[];
    window.__fixtureCache={reads:0,deletions:0,lastGotValue:false,lastGotView:false,sessionAuthenticated:false,
      sessionScopeShape:false,sessionEpochShape:false,authMatchesStored:false};
    let storedScope,storedEpoch,sessionScope,sessionEpoch;
    function recordMatch(){
      if(!storedScope||!sessionScope||!storedEpoch||!sessionEpoch)return;
      const [format,origin,owner]=JSON.parse(storedScope);
      window.__fixtureCache.authMatchesStored=format===1&&origin===location.origin&&owner===sessionScope&&storedEpoch===sessionEpoch;
    }
    const get=IDBObjectStore.prototype.get;
    IDBObjectStore.prototype.get=function(key){
      const result=get.apply(this,arguments);
      if(this.transaction.db.name==='private-owner-graph-topology-v1'&&this.name==='checkpoint'&&key==='latest'){
        window.__fixtureCache.reads++;
        result.addEventListener('success',()=>{
          const item=result.result;
          window.__fixtureCache.lastGotValue=Boolean(item);
          window.__fixtureCache.lastGotView=Boolean(item?.value?.view);
          storedScope=item?.scope;storedEpoch=item?.value?.epoch;
          recordMatch();
        });
      }
      return result;
    };
    const remove=IDBObjectStore.prototype.delete;
    IDBObjectStore.prototype.delete=function(key){
      if(this.transaction.db.name==='private-owner-graph-topology-v1'&&this.name==='checkpoint'&&key==='latest')window.__fixtureCache.deletions++;
      return remove.apply(this,arguments);
    };
    window.fetch=function(input,...args){
      const url=new URL(input instanceof Request?input.url:input,location.href);
      const answer=fetchOriginal.call(this,input,...args);
      if(url.origin===location.origin&&url.pathname==='/api/v1/session'&&(args[0]?.method??'GET')==='GET'){
        void answer.then(r=>r.clone().json()).then(result=>{
          window.__fixtureCache.sessionAuthenticated=result.authenticated===true;
          sessionScope=result.graph_cache_scope;sessionEpoch=result.graph_cache_epoch;
          window.__fixtureCache.sessionScopeShape=/^[a-f0-9]{64}$/.test(sessionScope);
          window.__fixtureCache.sessionEpochShape=/^[a-f0-9]{64}$/.test(sessionEpoch);
          recordMatch();
        }).catch(()=>{});
      }
      if(url.origin!==location.origin||url.pathname!=='/api/v1/events'||url.searchParams.get('wire')!=='graph-v1'
          ||window.name!=='hold-qa-warm')return answer;
      return Promise.all([answer,new Promise(resolve=>{window.__fixtureRelease=resolve;})]).then(([response])=>{
        // Read only names, never keep or log payloads, against the isolated fixture.
        const reader=response.clone().body.getReader(),decoder=new TextDecoder();
        void (async()=>{
          let part='';
          for(;;){
            const {done,value}=await reader.read();
            if(done)return;
            const lines=(part+decoder.decode(value,{stream:true})).split('\n');
            part=lines.pop();
            for(const line of lines)if(line.startsWith('event: '))window.__fixtureFrames.push(line.slice(7).trim());
          }
        })().catch(()=>{});
        return response;
      });
    };
  });
  const requests=[];
  context.on('request',r=>{
    const u=new URL(r.url());
    if(u.origin===origin)requests.push({path:u.pathname,wire:u.searchParams.get('wire'),
      after:u.searchParams.has('after'),rev:u.searchParams.has('revision')});
  });
  const eventReq=()=>requests.filter(r=>r.path==='/api/v1/events');
  const graphReq=()=>requests.filter(r=>r.path==='/api/v1/graph'||r.path.startsWith('/api/v1/graph/'));
  const waitGraph=()=>page.waitForFunction(()=>window.__graphViewer?.snapshot().renderedFrames>1&&Boolean(window.__graphViewer.lodAuditData()));
  const status=page.locator('#connection-status');
  const pose=()=>page.evaluate(()=>{
    const viewer=window.__graphViewer,{camera,revision,nodeSlots}=viewer.snapshot(),data=viewer.lodAuditData();
    return {doc:window.__fixtureDocument,revision,nodeSlots,camera:[...camera.position,...camera.target,...camera.projectionMatrix],
      bits:Array.from(new Uint32Array(data.visual_positions.buffer,data.visual_positions.byteOffset,data.visual_positions.length)),
      edges:Array.from(data.source_edges)};
  });

  const packed=process.env.GRAPH_BROWSER_VARIANT==='packed';
  await page.goto(origin+(packed?'/visual/':''));
  if(packed){
    const release=page.locator('.visual-release-version');
    await expect(release).toHaveText('Визуал: assertion-memory-visual-v0.0.0-browser-fixture');
    await expect(release).toHaveCSS('position','fixed');
    await expect(page.locator('#visual-queue-open')).toBeHidden();
  }
  expect(await page.evaluate(()=>Boolean(document.createElement('canvas').getContext('webgl2'))),
    'Installed sandboxed browser must supply WebGL2').toBe(true);
  await page.locator('#password').fill('synthetic-only-owner');
  await page.locator('#login-button').click();
  await expect(status).toHaveText('Live · обновляется');
  await waitGraph();
  await expect(page.locator('#space')).toBeVisible();
  if(packed){
    expect(requests.some(r=>/^\/visual\/assets\/index-[\w-]+\.js$/.test(r.path))).toBe(true);
    expect(requests.some(r=>/^\/visual\/assets\/index-[\w-]+\.css$/.test(r.path))).toBe(true);
    expect(requests.some(r=>/^\/visual\/assets\/graph\.worker-[\w-]+\.js$/.test(r.path))).toBe(true);
  }
  if(packed)await expect(page.locator('#visual-queue-open')).toBeVisible();
  const cold=await pose();
  expect(eventReq()).toEqual([{path:'/api/v1/events',wire:'graph-v1',after:false,rev:false}]);
  expect(graphReq()).toEqual([]);
  await page.waitForFunction(rev=>new Promise(resolve=>{
    const open=indexedDB.open('private-owner-graph-topology-v1',1);
    // If the application's cache isn't present yet do not create or pre-seed it.
    open.onupgradeneeded=()=>open.transaction.abort();
    open.onerror=()=>resolve(false);
    open.onsuccess=()=>{
      const db=open.result;
      if(!db.objectStoreNames.contains('checkpoint')){db.close();resolve(false);return;}
      const read=db.transaction('checkpoint').objectStore('checkpoint').get('latest');
        read.onsuccess=()=>{db.close();resolve(read.result?.value?.revision===rev&&Boolean(read.result.value.view));};
      read.onerror=()=>{db.close();resolve(false);};
    };
  }),cold.revision);

  await page.evaluate(()=>{window.name='hold-qa-warm';});
  requests.length=0;
  await page.reload();
  await page.waitForFunction(()=>typeof window.__fixtureRelease==='function',null,{timeout:10000});
  // The in-page fetch gate may be armed before Playwright delivers the
  // out-of-process Chromium request notification. Wait for that observation.
  await expect.poll(()=>eventReq().length,{timeout:5000}).toBeGreaterThan(0);
  const resumeAttempt=eventReq();
  if(packed&&resumeAttempt[0]?.after!==true){
    console.info('Packed warm checkpoint diagnostic '+JSON.stringify(await page.evaluate(()=>window.__fixtureCache)));
  }
  expect(resumeAttempt).toEqual([{path:'/api/v1/events',wire:'graph-v1',after:true,rev:true}]);
  await expect(status).toHaveText('Снимок · подключаемся к Live');
  await waitGraph();
  const warm=await pose();
  expect(warm.revision).toBe(cold.revision);
  expect(warm.bits).toEqual(cold.bits);
  expect(warm.edges).toEqual(cold.edges);

  await page.evaluate(()=>{window.name='';window.__fixtureRelease();});
  await expect(status).toHaveText('Live · обновляется');
  await page.getByRole('button',{name:'Приблизить',exact:true}).click();
  await page.waitForFunction(previous=>window.__graphViewer.snapshot().camera.position.some((x,i)=>Math.abs(x-previous[i])>1e-4),warm.camera.slice(0,3));
  const before=await pose();

  execFileSync(process.env.GRAPH_FIXTURE_PYTHON||'python3',['-c',[
    'import sqlite3,sys',
    "with sqlite3.connect('file:'+sys.argv[1]+'?mode=rw',uri=True) as c:",
    ' assert c.execute("SELECT count(*) FROM memory_assertions").fetchone()==(6,)',
    " c.execute('INSERT INTO memory_assertions VALUES(?,?,?,?,?,?,?,?,?)',('zz-qa-live-added','Synthetic update','actor','saved','session','2025-01-01T00:00:01+00:00','2025-01-01T00:00:01+00:00','s','{}'))",
    " c.execute('UPDATE memory_state SET version=version+1 WHERE singleton=1')",
  ].join('\n'),db]);
  await page.waitForFunction(({rev,n})=>{
    const s=window.__graphViewer?.snapshot();
    return s?.revision&&s.revision!==rev&&s.nodeSlots===n+1&&window.__graphViewer.lodAuditData()?.revision===s.revision;
  },{rev:before.revision,n:before.nodeSlots},{timeout:15000});
  const after=await pose();
  expect(after.doc).toBe(before.doc);
  expect(after.bits.slice(0,before.bits.length)).toEqual(before.bits);
  expect(after.edges.slice(0,before.edges.length)).toEqual(before.edges);
  after.camera.forEach((v,i)=>expect(v).toBeCloseTo(before.camera[i],7));
  const frames=await page.evaluate(()=>window.__fixtureFrames);
  expect(frames[0]).toBe('hello');
  expect(frames).toContain('caught-up');
  expect(frames).toContain('delta');
  expect(frames).not.toContain('snapshot-start');
  expect(frames).not.toContain('reset');
  expect(eventReq()).toHaveLength(1);
  expect(graphReq()).toEqual([]);
  await expect(status).toHaveText('Live · обновляется');
  console.info('Browser verified cold cache, held-network warm paint, one authentic SSE delta, and fixed camera/geometry');

  // Assert the product update above independently; now perform the actual
  // tab hide/return and make sure it doesn't rebuild the settled graph.
  // window.open with no popup features creates a normal tab in the same
  // Chrome window. Drive Chrome's own tab-strip shortcut, not DOM events.
  const [other]=await Promise.all([page.waitForEvent('popup',{timeout:8000}),page.evaluate(()=>{window.open('about:blank','_blank');})]);
  const [mainFocus,otherFocus]=await Promise.all([context.newCDPSession(page),context.newCDPSession(other)]);
  await page.bringToFront();
  await page.waitForFunction(()=>document.visibilityState==='visible'&&document.hasFocus(),null,{timeout:8000});
  const [mainWindow,otherWindow]=await Promise.all([mainFocus.send('Browser.getWindowForTarget'),otherFocus.send('Browser.getWindowForTarget')]);
  expect(mainWindow.windowId,'The two pages must be tabs in the same actual Chrome window').toBe(otherWindow.windowId);
  const tabSwitch=()=>execFileSync('xdotool',['key','--clearmodifiers','ctrl+Tab'],{timeout:4000});
  tabSwitch();
  await expect.poll(()=>page.evaluate(()=>document.visibilityState),{timeout:8000}).toBe('hidden');
  tabSwitch();
  await expect.poll(()=>page.evaluate(()=>document.visibilityState),{timeout:8000}).toBe('visible');
  const returned=await pose();
  expect(returned.doc).toBe(after.doc);
  expect(returned.revision).toBe(after.revision);
  expect(returned.bits).toEqual(after.bits);
  expect(returned.edges).toEqual(after.edges);
  returned.camera.forEach((v,i)=>expect(v).toBeCloseTo(after.camera[i],7));
  expect(eventReq()).toHaveLength(1);
  expect(graphReq()).toEqual([]);
  await Promise.all([mainFocus.detach(),otherFocus.detach()]);
  await other.close();

  // Same packaged frontend and real Graph listener, with only one worker apply
  // artificially rejected. A resume of that cursor would replay the bad delta.
  await page.evaluate(()=>{window.__qaRejectNextDelta=true;});
  execFileSync(process.env.GRAPH_FIXTURE_PYTHON||'python3',['-c',[
    'import sqlite3,sys',
    "with sqlite3.connect('file:'+sys.argv[1]+'?mode=rw',uri=True) as c:",
    ' assert c.execute("SELECT count(*) FROM memory_assertions").fetchone()==(7,)',
    " c.execute('INSERT INTO memory_assertions VALUES(?,?,?,?,?,?,?,?,?)',('zz-qa-live-recovered','Synthetic retry update','actor','saved','session','2025-01-01T00:00:02+00:00','2025-01-01T00:00:02+00:00','s','{}'))",
    " c.execute('UPDATE memory_state SET version=version+1 WHERE singleton=1')",
  ].join('\n'),db]);
  await page.waitForFunction(({rev,n})=>{
    const s=window.__graphViewer?.snapshot();
    return s?.revision&&s.revision!==rev&&s.nodeSlots===n+1&&window.__graphViewer.lodAuditData()?.revision===s.revision;
  },{rev:returned.revision,n:returned.nodeSlots},{timeout:15000});
  const recovered=await pose();
  expect(await page.evaluate(()=>window.__qaRejectedDeltas)).toBe(1);
  expect(eventReq()).toEqual([
    {path:'/api/v1/events',wire:'graph-v1',after:true,rev:true},
    {path:'/api/v1/events',wire:'graph-v1',after:false,rev:false},
  ]);
  expect(graphReq()).toEqual([]);
  expect(recovered.doc).toBe(returned.doc);
  expect(recovered.bits.slice(0,returned.bits.length)).toEqual(returned.bits);
  expect(recovered.edges.slice(0,returned.edges.length)).toEqual(returned.edges);
  recovered.camera.forEach((v,i)=>expect(v).toBeCloseTo(returned.camera[i],7));
  await expect(status).toHaveText('Live · обновляется');
  console.info('Browser verified real graph recovery from one rejected worker apply without scene movement');
});

test('owner poll packed queue remains visible and readable after WebGL creation fails',async({nativeBrowser:{context,page}})=>{
  test.skip(process.env.GRAPH_BROWSER_VARIANT!=='packed','queue overlay is present only in the packaged release');
  const base=realpathSync(process.env.GRAPH_BROWSER_FIXTURE);
  const origin='https://127.0.0.1:'+Number(readFileSync(join(base,'fixture-port'),'utf8'));
  await context.route('**/*',route=>{
    const u=new URL(route.request().url());
    return u.origin===origin||['about:','blob:','data:'].includes(u.protocol)?route.continue():route.abort();
  });
  await page.addInitScript(()=>{
    const original=HTMLCanvasElement.prototype.getContext;
    HTMLCanvasElement.prototype.getContext=function(type,...args){
      return type==='webgl2'?null:original.call(this,type,...args);
    };
  });
  const graph=[],wire=[],queue=[];
  page.on('request',request=>{
    const url=new URL(request.url());
    if(url.origin!==origin)return;
    if(url.pathname==='/api/v1/graph'||url.pathname.startsWith('/api/v1/graph/'))graph.push(url.pathname);
    if(url.pathname==='/api/v1/events'&&url.searchParams.get('wire')==='graph-v1')wire.push(url.pathname);
    if(url.pathname==='/api/v1/capabilities'&&url.searchParams.get('queue_status')==='1')queue.push(url.pathname);
  });
  await page.goto(origin+'/visual/');
  const login=page.locator('#password');
  await login.fill('synthetic-only-owner');
  await page.locator('#login-button').click();
  await expect(page.locator('html')).toHaveAttribute('data-owner-graph-failure','renderer-unavailable');
  await expect(page.locator('html')).toHaveAttribute('data-owner-graph-render','scene-init-unavailable');
  await expect(page.locator('#loading-detail')).toHaveText('Не удалось запустить карту. Проверьте WebGL 2 и аппаратное ускорение.');
  await page.locator('#visual-queue-open').click();
  await expect(page.locator('#visual-queue')).toBeVisible();
  await expect(page.locator('#visual-queue .queue-meta')).toHaveText('TEST · База fixture-base');
  expect(queue.length).toBeGreaterThan(0);
  expect(wire).toEqual([]);
  expect(graph).toContain('/api/v1/graph');
  expect(graph.some(path=>path.endsWith('/identities'))).toBe(true);
  await page.waitForTimeout(1300);
  expect(graph.filter(path=>path==='/api/v1/graph')).toHaveLength(1);
});

test('TEST owner can use visible node preview without any mutation authority',async({nativeBrowser:{context,page}})=>{
  test.skip(process.env.GRAPH_BROWSER_VARIANT==='packed','source-built native Visual owns the preview button');
  const base=realpathSync(process.env.GRAPH_BROWSER_FIXTURE);
  const port=Number(readFileSync(join(base,'preview-port'),'utf8'));
  expect(Number.isInteger(port)&&port>1024&&port<65536).toBe(true);
  const origin='https://127.0.0.1:'+port;
  const node=readFileSync(join(base,'preview-node'),'utf8');
  const expectedSHA=readFileSync(join(base,'preview-db-sha'),'utf8');
  const nodePath='/api/v1/nodes/'+encodeURIComponent(node);
  const entry=new URL(origin);
  entry.searchParams.set('kind','node');
  entry.searchParams.set('id',node);
  const effects=[];
  let loggedIn=false;
  await context.route('**/*',route=>{
    const req=route.request(), url=new URL(req.url());
    if(url.origin!==origin)return ['about:','blob:','data:'].includes(url.protocol)?route.continue():route.abort();
    if(loggedIn&&url.pathname.startsWith('/api/')&&!['GET','HEAD'].includes(req.method())){
      effects.push([req.method(),url.pathname]);
      return route.abort();
    }
    return route.continue();
  });
  await page.goto(entry.href,{waitUntil:'domcontentloaded'});
  const toggle=page.getByRole('button',{name:'Проверить удаление',exact:true});
  await expect(toggle).toHaveCount(0);
  const anon=await page.evaluate(async()=>await fetch('/api/v1/capabilities',{cache:'no-store'}).then(async r=>({status:r.status,value:r.ok?await r.json():null})));
  expect(anon.status===401||anon.value?.capabilities?.owner_node_removal_preview!==true).toBe(true);
  await page.locator('#password').fill('synthetic-only-owner');
  const login=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/v1/session'&&r.request().method()==='POST'&&r.status()===200);
  await page.locator('#login-button').click();
  await login;
  loggedIn=true;
  const caps=await page.evaluate(async()=>await fetch('/api/v1/capabilities',{cache:'no-store'}).then(r=>r.json()));
  expect(caps.capabilities.owner_node_removal_preview).toBe(true);
  await expect(page.locator('#reader .assertion-text')).toHaveText('Fictional node preview');
  const response=page.waitForResponse(r=>{const u=new URL(r.url());return u.origin===origin&&u.pathname===nodePath&&u.searchParams.get('preview_removal')==='1';});
  await toggle.click();
  const preview=await response;
  expect(preview.request().method()).toBe('GET');
  expect(preview.status()).toBe(200);
  expect(await preview.json()).toEqual({eligible:true,reason:null,write_authority:false});
  await expect(page.getByText('Узел прошёл проверку. Удаление недоступно.',{exact:true})).toBeVisible();
  await expect(page.getByRole('button',{name:'Удалить',exact:true})).toHaveCount(0);
  expect(effects).toEqual([]);
  expect(createHash('sha256').update(readFileSync(join(base,'preview.sqlite3'))).digest('hex')).toBe(expectedSHA);
});

test('hello without graph data retries once and reaches real Live without a graph GET',async({nativeBrowser:{context,page}})=>{
  test.setTimeout(45_000);
  const base=realpathSync(process.env.GRAPH_BROWSER_FIXTURE);
  const origin='https://127.0.0.1:'+Number(readFileSync(join(base,'fixture-port'),'utf8'));
  const packed=process.env.GRAPH_BROWSER_VARIANT==='packed';
  await context.route('**/*',route=>{
    const u=new URL(route.request().url());
    return u.origin===origin||['about:','blob:','data:'].includes(u.protocol)?route.continue():route.abort();
  });
  await page.addInitScript(()=>{
    const fetchOriginal=window.fetch;
    let sessions=0;
    window.fetch=async function(input,options){
      const url=new URL(input instanceof Request?input.url:input,location.href);
      const response=await fetchOriginal.call(this,input,options);
      if(url.origin!==location.origin||url.pathname!=='/api/v1/events'||url.searchParams.get('wire')!=='graph-v1'||++sessions!==1)
        return response;
      if(!response.ok||!response.body)return response;
      const reader=response.body.getReader();
      const decoder=new TextDecoder(),encoder=new TextEncoder();
      return new Response(new ReadableStream({
        async start(controller){
          let buffered='';
          try{
            for(;;){
              const {done,value}=await reader.read();
              if(done)throw new Error('No real hello received from fixture');
              buffered+=decoder.decode(value,{stream:true});
              const boundary=/\r?\n\r?\n/.exec(buffered);
              if(boundary){
                const hello=buffered.slice(0,boundary.index+boundary[0].length);
                if(!hello.startsWith('event: hello\n'))throw new Error('Fixture did not open with hello');
                controller.enqueue(encoder.encode(hello));
                options.signal.addEventListener('abort',()=>controller.error(options.signal.reason),{once:true});
                break;
              }
            }
          }finally{void reader.cancel().catch(()=>{});}
        }
      }),{status:response.status,headers:response.headers});
    };
  });
  const events=[],graph=[];
  page.on('request',req=>{
    const url=new URL(req.url());
    if(url.origin!==origin)return;
    if(url.pathname==='/api/v1/events'&&url.searchParams.get('wire')==='graph-v1')events.push(url.pathname);
    if(url.pathname==='/api/v1/graph'||url.pathname.startsWith('/api/v1/graph/'))graph.push(url.pathname);
  });
  await page.goto(origin+(packed?'/visual/':''));
  await page.locator('#password').fill('synthetic-only-owner');
  await page.locator('#login-button').click();
  const attempt=await page.waitForFunction(()=>{
    const previous=JSON.parse(document.documentElement.dataset.ownerGraphLastAttempt??'null');
    return previous?.attempt===1&&previous.outcome==='initial-state-timeout'?previous:null;
  },null,{timeout:25_000});
  const timings=await attempt.jsonValue();
  expect(timings.headers_ms).not.toBeNull();
  expect(timings.hello_ms).not.toBeNull();
  await expect(page.locator('#connection-status')).toHaveText('Live · обновляется',{timeout:10_000});
  await page.waitForFunction(()=>window.__graphViewer?.snapshot().renderedFrames>1&&Boolean(window.__graphViewer.lodAuditData()));
  expect(events).toHaveLength(2);
  expect(graph).toEqual([]);
});

// This read-only witness shares the fixture's one pending packet. Run it
// before the next case confirms physical deletion of that packet.
test('packed owner queue loads while Graph Live is still waiting for headers',async({nativeBrowser:{context,page}})=>{
  test.skip(process.env.GRAPH_BROWSER_VARIANT!=='packed','queue overlay is part of the packed release');
  const base=realpathSync(process.env.GRAPH_BROWSER_FIXTURE);
  const origin='https://127.0.0.1:'+Number(readFileSync(join(base,'batch-port'),'utf8'));
  let releaseLive,releaseQueue;
  let liveRequests=0;
  const holdLive=new Promise(resolve=>{releaseLive=resolve;});
  const holdQueue=new Promise(resolve=>{releaseQueue=resolve;});
  const graphReads=[],queueReads=[],mutations=[];
  await context.route('**/*',async route=>{
    const req=route.request(),url=new URL(req.url());
    if(url.origin!==origin)return ['about:','blob:','data:'].includes(url.protocol)?route.continue():route.abort();
    if(url.pathname==='/api/v1/graph'||url.pathname.startsWith('/api/v1/graph/'))graphReads.push(req.method());
    if(/^\/api\/v1\/processing\/(?:items\/remove(?:\/prepare)?|database\/clear-v2|pause)$/.test(url.pathname)&&req.method()!=='GET')mutations.push(req.method());
    if(url.pathname==='/api/v1/events'&&url.searchParams.get('wire')==='graph-v1'){
      liveRequests++;await holdLive;return route.abort().catch(()=>{});
    }
    if(url.pathname==='/api/v1/capabilities'&&url.searchParams.get('queue_status')==='1'){
      queueReads.push(req);await holdQueue;
    }
    return route.continue();
  });
  try{
    await page.goto(origin+'/visual/');
    await expect(page.locator('#visual-queue-open')).toBeHidden();
    await page.locator('#password').fill('synthetic-only-owner');
    await page.locator('#login-button').click();
    await expect.poll(()=>liveRequests,{timeout:4000}).toBeGreaterThan(0);
    await page.locator('#visual-queue-open').click();
    await expect.poll(()=>queueReads.length,{timeout:4000}).toBeGreaterThan(0);
    // Re-enter the ordinary queue listener's Graph startup signal before the
    // explicit refresh receives headers, without touching auth or queue state.
    await page.evaluate(()=>window.dispatchEvent(new CustomEvent('owner-live-startup')));
    const first=queueReads[0];
    const firstResponse=first.response();
    releaseQueue();
    expect((await firstResponse)?.status()).toBe(200);
    const queue=page.locator('#visual-queue');
    await expect(queue.locator('.queue-meta')).toHaveText(/^TEST · База /);
    await expect(queue.getByRole('heading',{name:'Пакет реплик · 2',exact:true})).toBeVisible();
    await queue.getByRole('button',{name:'Удалить пакет из очереди',exact:true}).click();
    await expect(queue.getByRole('button',{name:'Подтвердить удаление',exact:true})).toBeVisible();
    await queue.getByRole('button',{name:'Отмена',exact:true}).click();
    expect(graphReads).toEqual([]);
    expect(mutations).toEqual([]);
  }finally{releaseQueue();releaseLive();}
});

test('packed owner cancels or confirms the deletion of a complete pending batch',async({nativeBrowser:{context,page}})=>{
  test.skip(process.env.GRAPH_BROWSER_VARIANT!=='packed','queue overlay is part of the packed release');
  const base=realpathSync(process.env.GRAPH_BROWSER_FIXTURE);
  const origin='https://127.0.0.1:'+Number(readFileSync(join(base,'batch-port'),'utf8'));
  await context.route('**/*',route=>{
    const url=new URL(route.request().url());
    return url.origin===origin||['about:','blob:','data:'].includes(url.protocol)?route.continue():route.abort();
  });
  await page.goto(origin+'/visual/');
  await page.locator('#password').fill('synthetic-only-owner');
  await page.locator('#login-button').click();
  await page.locator('#visual-queue-open').click();
  const queue=page.locator('#visual-queue');
  const card=queue.getByRole('heading',{name:'Пакет реплик · 2',exact:true});
  const remove=queue.getByRole('button',{name:'Удалить пакет из очереди',exact:true});
  const confirm=queue.getByRole('button',{name:'Подтвердить удаление',exact:true});
  await expect(card).toBeVisible();
  await remove.click();
  await queue.getByRole('button',{name:'Отмена',exact:true}).click();
  expect(existsSync(join(base,'batch-deletion.json'))).toBe(false);
  await expect(card).toBeVisible();
  await remove.click();
  await confirm.click();
  await expect(card).toHaveCount(0);
  expect(JSON.parse(readFileSync(join(base,'batch-deletion.json'),'utf8'))).toEqual({
    counts:{memory_raw_events:0,memory_capture_jobs:0},replay_denied:true,
  });
});

test('packed owner enrolls and revokes a device without sharing its key',async({nativeBrowser:{context,page}})=>{
  test.skip(process.env.GRAPH_BROWSER_VARIANT!=='packed','device UI is part of the packed release');
  const base=realpathSync(process.env.GRAPH_BROWSER_FIXTURE);
  const origin='https://127.0.0.1:'+Number(readFileSync(join(base,'batch-port'),'utf8'));
  await context.route('**/*',route=>{
    const url=new URL(route.request().url());
    return url.origin===origin||['about:','blob:','data:'].includes(url.protocol)?route.continue():route.abort();
  });
  const devicePath='/api/v1/processing/devices';
  const readRegistry=()=>page.evaluate(async path=>{
    const response=await fetch(path,{cache:'no-store'});
    return {status:response.status,items:response.ok?(await response.json()).items:null};
  },devicePath);
  await page.goto(origin+'/visual/');
  const devices=page.locator('#owner-devices');
  await expect(devices).toBeHidden();
  expect((await readRegistry()).status).toBe(401);
  await page.locator('#password').fill('synthetic-only-owner');
  await page.locator('#login-button').click();
  await page.locator('#visual-queue-open').click();
  await expect(devices).toBeVisible();
  await expect(devices.getByText('Окружение: TEST')).toBeVisible();
  const label='Fictional travel laptop';
  // A synthetic digest only; no bearer key is created or passed to the page.
  const digest='a'.repeat(64);
  await devices.getByLabel('Название').fill(label);
  await devices.getByLabel('Отпечаток SHA‑256').fill('sha256:'+digest);
  await devices.getByRole('button',{name:'Проверить устройство'}).click();
  const confirm=devices.getByRole('button',{name:'Подтвердить',exact:true});
  await expect(confirm).toBeVisible();
  expect((await readRegistry()).items).toEqual([]);
  await confirm.click();
  const item=devices.getByRole('listitem').filter({hasText:label});
  await expect(item).toBeVisible();
  expect((await readRegistry()).items).toEqual([{fingerprint:digest,label,revocable:true}]);
  await item.getByRole('button',{name:'Отозвать'}).click();
  await confirm.click();
  await expect(item).toHaveCount(0);
  expect((await readRegistry()).items).toEqual([]);
});

test('packed TEST owner explicitly confirms removal through native writer',async({nativeBrowser:{context,page}})=>{
  test.skip(process.env.GRAPH_BROWSER_VARIANT!=='packed','actual node confirmation is a packed overlay');
  const dir=realpathSync(process.env.GRAPH_BROWSER_FIXTURE);
  expect(existsSync(join(dir,'preview-port'))).toBe(false);
  const port=Number(readFileSync(join(dir,'delete-fixture-port'),'utf8'));
  expect(Number.isInteger(port)&&port>1024&&port<65536).toBe(true);
  const origin='https://127.0.0.1:'+port;
  const pins=JSON.parse(readFileSync(join(dir,'delete-test-pins'),'ascii'));
  const effect='/api/v1/processing/graph-nodes/remove';
  const entry=new URL('/visual/',origin);
  entry.searchParams.set('kind','node');
  entry.searchParams.set('id',pins.target);
  const transitions=[];
  await context.route('**/*',route=>{
    const url=new URL(route.request().url());
    return url.origin===origin||['about:','blob:','data:'].includes(url.protocol)?route.continue():route.abort();
  });
  const api=async(path)=>page.evaluate(async path=>{
    const r=await fetch(path,{cache:'no-store'});
    return {status:r.status,data:await r.json()};
  },path);
  page.on('request',r=>{
    const url=new URL(r.url());
    if(url.origin===origin&&(url.pathname===effect||url.pathname===effect+'/prepare'))transitions.push(r.method());
  });
  await page.goto(entry.href);
  const remove=page.getByRole('button',{name:'Удалить мысль',exact:true});
  await expect(remove).toHaveCount(0);
  await page.locator('#password').fill('synthetic-only-owner');
  await page.locator('#login-button').click();
  await expect(page.locator('#reader .assertion-text')).toHaveText('Fictional thought for confirmed deletion');
  const cap=await api('/api/v1/capabilities');
  expect(cap.data.owner_graph_node_removal).toEqual({version:1,stage:'test'});
  expect(cap.data.capabilities.owner_machine_devices_v1).not.toBe(true);
  const graph=await api('/api/v1/graph');
  expect(graph.status).toBe(200);
  const initial=graph.data.revision;
  const target='/api/v1/nodes/'+encodeURIComponent(pins.target);
  const at=(path,revision)=>path+'?revision='+encodeURIComponent(revision);
  const waitEffect=(method,path)=>page.waitForResponse(r=>r.url()===origin+path&&r.request().method()===method);
  const confirm=page.getByRole('button',{name:'Подтвердить удаление',exact:true});
  const prepare=waitEffect('POST',effect+'/prepare');
  await remove.click();
  expect((await prepare).status()).toBe(200);
  await expect(confirm).toBeVisible();
  expect((await api(at(target,initial))).status).toBe(200);
  expect(transitions).toEqual(['POST']);
  await page.getByRole('button',{name:'Отмена',exact:true}).click();
  await expect(remove).toBeVisible();
  expect(transitions).toEqual(['POST']);
  const reacquire=waitEffect('POST',effect+'/prepare');
  await remove.click();
  expect((await reacquire).status()).toBe(200);
  const commit=waitEffect('PUT',effect);
  await confirm.click();
  const response=await commit;
  expect(response.status()).toBe(200);
  const result=await response.json();
  expect(result).toMatchObject({stage:'test',thought_id:pins.thought,thought_version:pins.version,removed:true});
  expect(result.source_revision).not.toBe(pins.initial_source_revision);
  expect(transitions).toEqual(['POST','POST','PUT']);
  await expect.poll(async()=>{
    const next=await api('/api/v1/graph');
    return next.status===200&&typeof next.data.revision==='string'&&next.data.revision!==initial;
  }).toBe(true);
  const current=await api('/api/v1/graph');
  expect(current.status).toBe(200);
  expect(current.data.source_revision).not.toBe(graph.data.source_revision);
  expect((await api(at(target,current.data.revision))).status).toBe(404);
  expect((await api(at('/api/v1/nodes/'+encodeURIComponent(pins.survivor),current.data.revision))).status).toBe(200);
});

test('owner poll restores a stale cached view then applies only the new delta in place',async({nativeBrowser:{context,page}})=>{
  const dir=realpathSync(process.env.GRAPH_BROWSER_FIXTURE),db=realpathSync(join(dir,'fixture.sqlite3'));
  const origin='https://127.0.0.1:'+Number(readFileSync(join(dir,'fixture-port'),'utf8'));
  const packed=process.env.GRAPH_BROWSER_VARIANT==='packed';
  const requests=[];
  let pausePoll=false,releasePoll;
  try{
    await context.route('**/*',async route=>{
      const req=route.request(),url=new URL(req.url());
      if(url.origin!==origin)return ['about:','blob:','data:'].includes(url.protocol)?route.continue():route.abort();
      if(url.pathname==='/api/v1/events'||url.pathname==='/api/v1/graph'||url.pathname.startsWith('/api/v1/graph/'))
        requests.push({path:url.pathname,delivery:url.searchParams.get('delivery'),after:url.searchParams.has('after')});
      if(pausePoll&&url.pathname==='/api/v1/events'&&url.searchParams.get('delivery')==='poll'){
        await new Promise(resolve=>{releasePoll=resolve;});
      }
      await route.continue().catch(()=>{});
    });
    const view=()=>page.evaluate(()=>{
      const viewer=window.__graphViewer,{revision,nodeSlots,camera}=viewer.snapshot(),data=viewer.lodAuditData();
      return {revision,nodeSlots,camera:[...camera.position,...camera.target,...camera.projectionMatrix],
        positions:Array.from(new Uint32Array(data.visual_positions.buffer,data.visual_positions.byteOffset,data.visual_positions.length)),
        edges:Array.from(data.source_edges)};
    });
    const rendered=()=>page.waitForFunction(()=>window.__graphViewer?.snapshot().renderedFrames>1&&Boolean(window.__graphViewer.lodAuditData()));
    await page.goto(origin+(packed?'/visual/':'/'));
    await page.locator('#password').fill('synthetic-only-owner');
    await page.locator('#login-button').click();
    await rendered();
    const initial=await view();
    await page.waitForFunction(rev=>new Promise(resolve=>{
      const open=indexedDB.open('private-owner-graph-topology-v1',1);
      open.onupgradeneeded=()=>open.transaction.abort();
      open.onerror=()=>resolve(false);
      open.onsuccess=()=>{
        const db=open.result;
        if(!db.objectStoreNames.contains('checkpoint')){db.close();resolve(false);return;}
        const read=db.transaction('checkpoint').objectStore('checkpoint').get('latest');
        read.onsuccess=()=>{db.close();resolve(read.result?.value?.revision===rev&&Boolean(read.result.value.view));};
        read.onerror=()=>{db.close();resolve(false);};
      };
    }),initial.revision);
    expect(requests.some(r=>r.path==='/api/v1/graph')).toBe(true);
    expect(requests.filter(r=>r.path==='/api/v1/events').every(r=>r.delivery==='poll')).toBe(true);

    pausePoll=true;requests.length=0;
    await page.reload();
    await expect.poll(()=>Boolean(releasePoll)).toBe(true);
    await rendered();
    const warm=await view();
    expect(warm.revision).toBe(initial.revision);
    expect(warm.positions).toEqual(initial.positions);
    await page.getByRole('button',{name:'Приблизить',exact:true}).click();
    await page.waitForFunction(previous=>window.__graphViewer.snapshot().camera.position.some((x,i)=>Math.abs(x-previous[i])>1e-4),warm.camera.slice(0,3));
    const before=await view();
    execFileSync(process.env.GRAPH_FIXTURE_PYTHON||'python3',['-c',[
      'import sqlite3,sys',
      "with sqlite3.connect('file:'+sys.argv[1]+'?mode=rw',uri=True) as db:",
      " db.execute('INSERT INTO memory_assertions VALUES(?,?,?,?,?,?,?,?,?)',('zzzz-qa-poll-new','Fictional poll delta','actor','saved','session','2025-01-01T00:00:01+00:00','2025-01-01T00:00:01+00:00','s','{}'))",
      " db.execute('UPDATE memory_state SET version=version+1 WHERE singleton=1')",
    ].join('\n'),db]);
    pausePoll=false;releasePoll();
    await page.waitForFunction(({rev,n})=>{
      const s=window.__graphViewer?.snapshot();
      return s?.revision&&s.revision!==rev&&s.nodeSlots===n+1&&window.__graphViewer.lodAuditData()?.revision===s.revision;
    },{rev:before.revision,n:before.nodeSlots},{timeout:15000});
    const after=await view();
    expect(after.positions.slice(0,before.positions.length)).toEqual(before.positions);
    expect(after.edges.slice(0,before.edges.length)).toEqual(before.edges);
    after.camera.forEach((value,i)=>expect(value).toBeCloseTo(before.camera[i],7));
    expect(requests.length).toBeGreaterThan(0);
    expect(requests.every(r=>r.path==='/api/v1/events'&&r.delivery==='poll'&&r.after)).toBe(true);
  }finally{pausePoll=false;releasePoll?.();}
});

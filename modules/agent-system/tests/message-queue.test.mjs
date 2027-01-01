import {strict as assert} from "node:assert";
import {readFileSync} from "node:fs";
import {test} from "node:test";

const bridge=readFileSync(new URL("../lib/review-tools.js",import.meta.url),"utf8");
const id=n=>"00000000-0000-0000-0000-"+String(n).padStart(12,"0");
const request={staff:id(1),employee:id(2),author:"Author",text:"First",card:id(5),source:id(6)};
const current=job=>job.properties.status==="Назначена";
const chat=n=>({markdown:"[Написать в рабочий чат](https://chatgpt.com/local/"+id(n)+")"});
const member=n=>({id:id(n),title:"Peer"+n,type:"collectionItem",properties:{state:"Работает",
  availability:"Принимает задачи"},content:[chat(n+100)]});
function fixture(self) {
  let now=0;
  const Clock=class extends Date {static now(){return now;}};
  const factory=Function("Date","return "+bridge)(Clock);
  const f={calls:[],writes:0,decisions:[],inputs:[],reads:[],delays:[],notices:[],replies:[],
    roster:{id:id(1),type:"collection",items:[member(2),member(3)]},
    job:{id:id(5),type:"collectionItem",properties:{status:"Назначена"},
      content:[{type:"text",id:id(6),markdown:"Current"}]}};
  f.io=factory({
    mcp__codex_apps__craft_craft_read:async({command})=>{
      f.reads.push(command);
      if(f.throttle){f.throttle=false;return {isError:true,content:[{type:"text",text:
        "McpServerError: Craft space request limit exceeded. Retry after 17 seconds."}]};}
      if(f.readError) {
        const text=f.readError;f.readError=null;
        return {isError:true,content:[text].flat().map(t=>({type:"text",text:t}))};
      }
      if(f.beforeRead)await f.beforeRead(command);
      const records=[f.roster,f.job,...(f.board?[f.board]:[])];
      return {content:command.split("; ").map(query=>{
        const value=records.find(x=>x.id===query.split(" ")[2]);assert.ok(value);
        return {type:"text",text:JSON.stringify({data:[value]})};
      })};
    },
    exec_command:async o=>{
      f.calls.push(o.cmd);f.decisions.push(o.justification);
      if(f.beforePrompt)f.beforePrompt();
      if(f.badPrompt)return {session_id:f.calls.length,output:"invalid prompt"};
      if(f.blocked)return {exit_code:1,output:"Approval rejected"};
      return {session_id:f.calls.length,output:"Сообщение в рабочий чат: "};
    },
    write_stdin:async o=>{
      f.writes++;
      if(f.steps?.length) {
        if(o.chars)f.inputs.push(JSON.parse(o.chars));
        const step=f.steps.shift();
        if(step instanceof Error)throw step;
        return {session_id:o.session_id,output:step};
      }
      if(f.onInput)f.onInput(o);
      if(o.chars==="\u0003")return {exit_code:1,output:""};
      const payload=JSON.parse(o.chars);f.inputs.push(payload);
      const result=f.replies.shift()??"accepted";
      if(f.live)return {session_id:o.session_id,output:"accepted\n"};
      return {exit_code:result==="accepted"?0:1,output:result+"\n"};
    }
  },{self,repo:"/example/craft",space:id(4),profile:["/example/ssh.conf","example-host","/example/bin/codex"],
     delay:async seconds=>{f.delays.push(seconds);if(f.pause)await f.pause(seconds);now+=1000*seconds;}});
  f.io.onBusy=task=>f.notices.push(task);
  return f;
}

test("a temporary read failure is retried, a simultaneous policy decision stops it",async()=>{
  const f=fixture();f.readError="HTTP 500 Internal Server Error";
  assert.equal((await f.io.send(request,current,"submit")).kind,"submitted");
  assert.deepEqual(f.delays,[5]);
  assert.equal(f.inputs.length,1);
  for (const reason of ["approval required","blocked by policy","action not allowed","authentication required"]) {
    const q=fixture();q.readError="HTTP 503 "+reason;
    const [first,second]=await Promise.allSettled([
      q.io.send(request,current,"submit"),q.io.send(request,current,"submit")
    ]);
    assert.equal(first.status,"rejected");
    assert.equal(first.reason.message,"read denied");
    assert.deepEqual(second.value,{kind:"stopped",detail:"denied"});
    assert.deepEqual(q.delays,[]);
    assert.equal(q.reads.length,2);
    assert.equal(q.calls.length,0);
  }
});

test("joint reads honor every stop and the longest service pause",async()=>{
  const f=fixture();f.readError=["HTTP 500","HTTP 403 Forbidden"];
  await assert.rejects(()=>f.io.send(request,current,"submit"),/read denied/);
  assert.deepEqual(f.delays,[]);
  assert.equal(f.calls.length,0);
  const other=fixture();other.readError=["HTTP 500","invalid cursor"];
  await assert.rejects(()=>other.io.send(request,current,"submit"),/read failed/);
  assert.deepEqual(other.delays,[]);
  assert.equal(other.calls.length,0);
  const busy=fixture();busy.readError=["HTTP 500 Retry-After: 11","HTTP 503 Retry-After: 39"];
  assert.equal((await busy.io.send(request,current,"submit")).kind,"submitted");
  assert.deepEqual(busy.delays,[39]);
  assert.equal(busy.inputs.length,1);
});

test("ordinary sends are read-only by default; pinned source and recipient must exist",async()=>{
  const f=fixture();
  assert.equal((await f.io.send(request,current)).kind,"preview");
  assert.equal(f.reads.length,1);
  assert.equal((await f.io.send(request,()=>false,"submit")).kind,"changed");
  f.job.content=[];
  assert.equal((await f.io.send(request,current,"submit")).kind,"changed");
  assert.deepEqual(f.calls,[]);
});

test("the terminal only receives attributed text, the verified destination and two links",async()=>{
  const f=fixture();
  assert.deepEqual(await f.io.send(request,current,"submit"),{kind:"submitted"});
  assert.deepEqual(f.inputs,[{thread:id(102),space:id(4),card:id(5),source:id(6),text:"Author · First"}]);
  assert.equal(f.reads.length,2);
  assert.ok(!f.calls[0].includes(request.text));
  assert.ok(f.decisions[0].includes(id(102)) && f.decisions[0].includes("First"));
});

test("busy, disconnects and uncertain results keep the same text and revalidate every attempt",async()=>{
  const f=fixture();
  f.replies=["busy","busy 35","disconnected","unknown","busy","busy","accepted"];
  assert.equal((await f.io.send(request,current,"submit")).kind,"submitted");
  assert.equal(f.reads.length,14);
  assert.deepEqual(f.delays,[5,35,20,40,60,60]);
  assert.equal(f.notices.length,4);
  assert.ok(f.inputs.length===7&&f.inputs.every(x=>JSON.stringify(x)===JSON.stringify(f.inputs[0])));
  assert.match(f.decisions[2],/35000.*35/);
});

test("messages wait in order for one recipient but a different recipient can proceed", async()=>{
  const f=fixture();let resume,started;
  const waiting=new Promise(done=>{started=done;});
  f.pause=()=>new Promise(done=>{resume=done;started();});
  f.replies=["busy"];
  const a=f.io.send(request,current,"submit");
  const second={...request,text:"Second"}, b=f.io.send(second,current,"submit");
  second.text="Must not leak";
  await waiting;
  const c=await f.io.send({...request,text:"Other",employee:id(3)},current,"submit");
  assert.equal(c.kind,"submitted");
  assert.deepEqual(f.inputs.map(x=>x.thread),[id(102),id(103)]);
  resume();
  assert.deepEqual((await Promise.all([a,b])).map(x=>x.kind),["submitted","submitted"]);
  assert.deepEqual(f.inputs.map(x=>x.text),["Author · First","Author · Other","Author · First","Author · Second"]);
});

test("role, source and assignment changes stop before re-sending, even after terminal admission",async()=>{
  for(const change of [
    f=>f.roster.items[0].content=[chat(108)],f=>f.roster.items[0].properties.state="Архив",
    f=>f.roster.items[1].content=[chat(102)],f=>f.job.content[0].markdown="Changed",
    f=>f.job.properties.status="Закрыта",f=>f.job.content=[]
  ]) {
    const f=fixture();f.replies=["busy"];f.pause=()=>change(f);
    assert.equal((await f.io.send(request,current,"submit")).kind,"changed");
    assert.equal(f.calls.length,1);assert.equal(f.inputs.length,1);
    const g=fixture();g.beforePrompt=()=>change(g);
    assert.equal((await g.io.send(request,current,"submit")).kind,"changed");
    assert.equal(g.inputs.length,0);
  }
});

test("a throttled read is repeated before admission and only one input is sent",async()=>{
  const f=fixture();f.throttle=true;
  assert.equal((await f.io.send(request,current,"submit")).kind,"submitted");
  assert.deepEqual(f.delays,[17]);assert.equal(f.reads.length,3);
  assert.equal(f.inputs.length,1);
});

test("only known stop reasons can leave the terminal and none justify a retry",async()=>{
  for (const reason of ["dns","transport","timeout","conflict","quota","target","server",
      "request","start","handshake","resume","command","local"]) {
    const f=fixture();f.replies=["stopped "+reason];
    assert.deepEqual(await f.io.send(request,current,"submit"),{kind:"stopped",detail:reason});
    assert.equal(f.calls.length,1);
  }
  const g=fixture();g.replies=["stopped /private-example/address"];
  assert.deepEqual(await g.io.send(request,current,"submit"),{kind:"stopped",detail:"invalid"});
});

test("a denial or a wrong recipient is never retried",async()=>{
  for(const reason of ["wrong-target","denied","unsupported","stopped"]) {
    const f=fixture();f.replies=[reason];
    assert.deepEqual(await f.io.send(request,current,"submit"),{kind:"stopped",detail:reason});
    assert.equal(f.inputs.length,1);assert.deepEqual(f.delays,[]);
  }
});

test("an ordinary conversation can omit both links without creating a record",async()=>{
  const f=fixture(),{source,card,...short}=request;
  assert.equal((await f.io.send(short,job=>job===undefined,"submit")).kind,"submitted");
  assert.deepEqual(f.inputs,[{thread:id(102),text:"Author · First"}]);
  assert.ok(f.reads.every(x=>!x.includes(";")));
});

test("no partial link, command, unverified recipient or body with control characters",async()=>{
  const f=fixture();
  for(const problem of [{card:undefined},{source:undefined},{author:"-wrong"},{employee:"bad"},
    {text:"Two\nlines"},{text:"/command"},{text:"z".repeat(498)}]){
    await assert.rejects(()=>f.io.send({...request,...problem},current,"submit"));
  }
  await assert.rejects(()=>f.io.send(request,null,"submit"));
  assert.equal(f.calls.length,0);
});

test("changing the assigned person or a nested source stops the queued input",async()=>{
  for(const change of [
    job=>job.properties.assignee={relations:[{blockId:id(3)}]},
    job=>job.properties.owner={relations:[{blockId:id(4)}]},
    job=>job.content[0].content[0].markdown="Correction",
    job=>job.properties.result={reference:{blockId:id(19)}}
  ]) {
    const f=fixture();f.replies=["busy"];
    f.job.content[0].content=[{id:id(18),type:"text",markdown:"Original"}];
    f.pause=()=>change(f.job);
    const result=await f.io.send(request,current,"submit");
    assert.equal(result.kind,"changed");assert.equal(f.inputs.length,1);
  }
});

test("a later unrelated note or new display title for the same assignee does not cancel a retry",async()=>{
  const f=fixture();f.replies=["busy"];
  f.job.properties.assignee={relations:[{blockId:id(2),title:"Old"}]};
  f.pause=()=>{
    f.job.properties.assignee.relations[0].title="New";
    f.job.content.push({id:id(17),markdown:"Other"});
  };
  assert.equal((await f.io.send(request,current,"submit")).kind,"submitted");
  assert.deepEqual(f.inputs[0],f.inputs[1]);
});

test("a queued item is pinned before its predecessor completes and is checked again after waiting",async()=>{
  const f=fixture();let ready;
  const queued=new Promise(resolve=>{ready=resolve;});
  let first=true;
  f.replies=["busy"];f.pause=async()=>{
    await queued;f.job.content[0].markdown="Later edition";
  };
  const before=f.io.send(request,current,"submit");
  const after=f.io.send({...request,text:"Second"},()=>{
    if(first){first=false;ready();}
    return true;
  },"submit");
  assert.deepEqual((await Promise.all([before,after])).map(r=>r.kind),["changed","changed"]);
  assert.equal(f.inputs.length,1);
  assert.equal((await f.io.send(request,current,"submit")).kind,"submitted");
});

test("an ambiguous staff address cannot be used, even when the other entry contains old links",async()=>{
  for(const mutation of [
    team=>team.push(member(2)),
    team=>team[0].content.push(chat(104)),
    team=>team[1].content.push(chat(102)),
    team=>team[0].properties.state="Отстранён"
  ]) {
    const f=fixture();mutation(f.roster.items);
    assert.equal((await f.io.send(request,current,"submit")).kind,"changed");
    assert.equal(f.calls.length,0);
  }
});

test("the optional list cannot suppress delivery on a display error",async()=>{
  const f=fixture();
  f.replies=["busy"];
  f.io.onBusy=()=>{throw Error("display unavailable")};
  const result=await f.io.send(request,current,"submit");
  assert.equal(result.kind,"submitted");
  assert.equal(result.notice,"queue-unavailable");
  assert.equal(f.inputs.length,2);
});

test("approvals cannot be bypassed through retry or another message waiting on that route",async()=>{
  const f=fixture();
  f.replies=["denied"];
  const results=await Promise.all([f.io.send(request,current,"submit"),
    f.io.send({...request,text:"Another"},current,"submit")]);
  assert.deepEqual(results,[{kind:"stopped",detail:"denied"},{kind:"stopped",detail:"denied"}]);
  assert.equal(f.calls.length,1);
});

test("a failed request for a different case does not silently drop the next eligible send",async()=>{
  const f=fixture();let failed;
  const result=await Promise.allSettled([f.io.send(request,()=>{failed=true;throw Error("missing case");},"submit"),
    f.io.send({...request,text:"Independent"},current,"submit")]);
  assert.ok(failed);assert.equal(result[0].status,"rejected");
  assert.equal(result[1].value?.kind,"submitted");assert.equal(f.inputs.length,1);
  assert.equal(f.inputs[0].text,"Author · Independent");
});

test("an unadmitted terminal cannot get input or release a queued retry",async()=>{
  const f=fixture();f.blocked=true;
  const results=await Promise.all([f.io.send(request,current,"submit"),f.io.send(request,current,"submit")]);
  assert.ok(results.every(x=>x.kind==="stopped" && x.detail==="denied"));
  assert.equal(f.calls.length,1);assert.equal(f.inputs.length,0);
});

test("a confirmed start releases the queue and returns the live terminal for the caller to finish",async()=>{
  const f=fixture();f.live=true;
  const sent=await Promise.all([f.io.send(request,current,"submit"),
    f.io.send({...request,text:"Next"},current,"submit")]);
  assert.deepEqual(sent,[{kind:"submitted",session:1},{kind:"submitted",session:2}]);
  assert.equal(f.inputs.length,2);
});

const consult={staff:id(1),employee:id(2),card:id(5),source:id(6),notice:"consult"};
const clarify={...consult,notice:"clarify"};
function restricted() {
  const f=fixture(id(3));
  const [recipient,actor]=f.roster.items;
  recipient.title="Аметист";actor.title="Янтарь";
  recipient.properties.availability="По согласованию";
  recipient.properties.manager={reference:{blockId:actor.id}};
  f.job.content[0].markdown="[Янтарь](block://"+actor.id+") · [Аметист](block://"+recipient.id+")?";
  return f;
}
const agreed=()=>true;
test("ordinary messages need a direct destination, even if a caller approves stale data",async()=>{
  for (const availability of ["По согласованию",undefined,"Без связи"]) {
    const f=fixture();f.roster.items[0].properties.availability=availability;
    assert.equal((await f.io.send(request,agreed,"submit")).kind,"changed");
    assert.equal(f.calls.length,0);
  }
});
test("only the active manager can forward a signed readiness question, without a work order",async()=>{
  const f=restricted();
  assert.equal((await f.io.send(consult,agreed,"submit")).kind,"submitted");
  assert.deepEqual(f.inputs,[{thread:id(102),space:id(4),source:id(6),author:"Янтарь",notice:"consult"}]);
  for(const change of [
    f=>f.roster.items[0].properties.manager.reference.blockId=id(8),
    f=>f.roster.items[1].properties.state="Архив",
    f=>f.job.content[0].markdown="> "+f.job.content[0].markdown,
    f=>f.job.content[0].markdown="[Янтарь](block://"+id(3)+")?",
    f=>f.job.properties.status="Закрыта"
  ]) {
    const g=restricted();change(g);
    assert.equal((await g.io.send(consult,agreed,"submit")).kind,"changed");
    assert.equal(g.calls.length,0);
  }
});
test("a change of manager during a busy turn withdraws the previous route",async()=>{
  const f=restricted();f.replies=["busy"];
  f.pause=()=>{f.roster.items[0].properties.manager.reference.blockId=id(8)};
  assert.equal((await f.io.send(consult,agreed,"submit")).kind,"changed");
  assert.equal(f.inputs.length,1);
});
test("limited notices reject arbitrary text, authors, self-addressing and missing sources",async()=>{
  const f=restricted();
  for(const change of [{author:"Peer"},{text:"Do work"},{notice:"assign"},
    {employee:id(3)},{source:id(5)},{source:undefined}]){
    await assert.rejects(()=>f.io.send({...consult,...change},agreed,"submit"));
  }
  await assert.rejects(()=>fixture().io.send(consult,agreed,"submit"));
  assert.equal(f.inputs.length,0);
});

function shared() {
  const f=restricted();
  f.job.properties={status:"В работе",version:"A",owner:{relations:[{blockId:id(3)}]},
    assignee:{relations:[{blockId:id(2)}]}};
  f.roster.items[1].properties.availability="По согласованию";
  f.roster.items[1].properties.manager={reference:{blockId:id(91)}};
  f.roster.items[0].properties.manager={reference:{blockId:id(92)}};
  return f;
}
test("participants with different managers can clarify the same current case",async()=>{
  for(const direct of [null,0,1]){
    const f=shared();
    if(direct!==null)f.roster.items[direct].properties.availability="Принимает задачи";
    assert.equal((await f.io.send(clarify,agreed,"submit")).kind,"submitted");
    assert.deepEqual(f.inputs,[{thread:id(102),space:id(4),source:id(6),author:"Янтарь",notice:"clarify"}]);
  }
});
test("a mention alone cannot create a participant or revive a finished assignment",async()=>{
  for(const change of [
    f=>f.job.properties.status="Назначена",f=>f.job.properties.status="Отменена",
    f=>f.job.properties.assignee.relations=[],f=>f.job.properties.owner.relations=[],
    f=>f.job.content[0].markdown="[Other](block://"+id(9)+") "+f.job.content[0].markdown
  ]){
    const f=shared();change(f);
    assert.equal((await f.io.send(clarify,agreed,"submit")).kind,"changed");
    assert.equal(f.inputs.length,0);
  }
  const f=shared();f.replies=["busy"];
  f.pause=()=>{f.job.properties.due="2030-12-31"};
  assert.equal((await f.io.send(clarify,agreed,"submit")).kind,"changed");
  assert.equal(f.inputs.length,1);
});

function pack(f) {
  const entry={id:id(20),type:"collectionItem",title:"Three boxes",properties:{count:3,unit:"box"}};
  const list={id:id(19),type:"collection",items:[entry]};
  f.job.content[0]={id:id(6),type:"page",markdown:"List",content:[list]};
  return list;
}

test("rows inside a linked page are checked on retry and before the first queued input",async()=>{
  for(const mutate of [list=>list.items[0].properties.count=1,
    list=>list.items[0].title="One box",list=>list.items.pop(),list=>delete list.items,
    list=>list.items[0].properties.values=[{value:"one"}]]) {
    const f=fixture(),list=pack(f);
    f.replies=["busy"];
    let ready;
    const queued=new Promise(resolve=>{ready=resolve;});
    f.pause=async()=>{await queued;mutate(list);};
    const first=f.io.send(request,current,"submit");
    const second=f.io.send({...request,text:"Other check"},job=>{ready();return current(job);},"submit");
    const results=await Promise.all([first,second]);
    assert.deepEqual(results.map(x=>x.kind),["changed","changed"]);
    assert.equal(f.inputs.length,1);
  }
});

test("a reordered object is still current; a partial collection cannot prove freshness",async()=>{
  const f=fixture(),list=pack(f);
  f.replies=["busy"];
  f.pause=()=>{list.items[0].properties={unit:"box",count:3}};
  assert.equal((await f.io.send(request,current,"submit")).kind,"submitted");
  const g=fixture();delete pack(g).items;
  assert.equal((await g.io.send(request,current,"submit")).kind,"changed");
  assert.equal(g.inputs.length,0);
});

test("a known staff sender cannot address itself, use another name or keep writing after leaving",async()=>{
  await assert.rejects(()=>fixture(id(2)).io.send(request,agreed,"submit"));
  const g=fixture(id(3));
  assert.equal((await g.io.send(request,agreed,"submit")).kind,"changed");
  assert.equal(g.inputs.length,0);
  const f=fixture(id(3));f.replies=["busy"];
  f.pause=()=>{f.roster.items[1].properties.state="Архив";};
  assert.equal((await f.io.send({...request,author:"Peer3"},agreed,"submit")).kind,"changed");
  assert.equal(f.inputs.length,1);
});

const review=Function("return "+readFileSync(new URL("../lib/review.js",import.meta.url),"utf8"))();
function mixed() {
  const f=fixture(id(3));
  const rel=n=>({relations:[{blockId:id(n)}]});
  f.roster.items.push(member(4));
  f.roster.items[0].properties.reviews=rel(5);
  Object.assign(f.job,{title:"Work",metadata:{lastModifiedAt:"2026-11-01T00:00:00Z"},
    properties:{status:"На проверке",reviewer:rel(2),assignee:rel(3),owner:rel(4),
      result:{reference:{blockId:id(6)},title:"Published"},version:"v1"}});
  f.board={id:id(7),type:"collection",items:[f.job]};
  const run=review(f.io,{board:id(7),staff:id(1),self:id(3)});
  f.ask=(key="Peer2",question="Review")=>run({task:id(5),reviewer:key,question},"submit");
  f.say=(n=2)=>f.io.send({...request,employee:id(n),author:"Peer3",text:"Message"},()=>true,"submit");
  return f;
}
function gate(){
  let open;
  const wait=new Promise(resolve=>{open=resolve;});
  return {open,wait};
}

test("a received stop survives loss of the terminal before exit",async()=>{
  for(const method of ["ask","say"])for(const reason of [
    "denied","wrong-target","stopped","stopped quota","unsupported"
  ]) for(const cut of [0,1,reason.length]) {
    const f=mixed(),signal=reason+"\r\n";
    f.steps=[signal.slice(0,cut),signal.slice(cut),Error("connection reset"),Error("session not found")];
    const result=await f[method]();
    assert.deepEqual(result,{kind:"stopped",detail:reason.split(" ").at(-1)});
    assert.equal(f.inputs.length,1);
    assert.equal(f.calls.length,1);
    assert.deepEqual(f.delays,[]);
  }
});

test("a late refusal never inherits a retry from an earlier signal",async()=>{
  for(const method of ["say","ask"])for(const steps of [
    ["busy 17\n","denied\n"],["denied\n","busy\n"],
    ["denied",Error("connection reset"),Error("lost")],
    ["unknown\ndenied\n",Error("lost"),Error("lost")]
  ]) {
    const f=mixed();f.steps=steps;
    const result=await f[method]();
    assert.deepEqual(result,{kind:"stopped",detail:"denied"});
    assert.equal(f.calls.length,1);
    assert.equal(f.inputs.length,1);
    assert.deepEqual(f.delays,[]);
  }
});

test("a lost exit after a temporary reply keeps the longest known delay",async()=>{
  for(const method of ["ask","say"])for(const [wire,after] of [[35,12],[9,38]]) {
    const f=mixed();
    f.steps=["busy "+wire+"\n",Error("connection reset, Retry-After: "+after),Error("lost")];
    const result=await f[method]();
    assert.equal(result.kind,"submitted");
    assert.deepEqual(f.delays,[Math.max(wire,after)]);
    assert.equal(f.inputs.length,2);
    assert.deepEqual(f.inputs[0],f.inputs[1]);
    assert.equal(f.notices.length,1);
  }
});

test("terminal and read exceptions never echo a private tool diagnostic",async()=>{
  const secret="SENTINEL-PRIVATE";
  for(const method of ["ask","say"]) {
    for (const step of ["launch","stdin","probe","cancel","read"]) {
      const f=mixed();
      const refuse=()=>{throw new Error("Approval request rejected by user "+secret);};
      if(step==="launch")f.beforePrompt=refuse;
      if(step==="read")f.beforeRead=()=>{throw new Error("unexpected "+secret);};
      if(step==="cancel")f.badPrompt=true;
      f.onInput=({chars})=>{
        if(step==="probe" && chars)throw Error("connection reset "+secret);
        refuse();
      };
      await assert.rejects(f[method](),e=>e instanceof Error && !e.stack.includes(secret) &&
        (step==="read"?e.message==="read failed":e.message==="terminal denied"));
      assert.deepEqual(f.delays,[]);
      assert.equal(f.calls.length,step==="read"?0:1);
      assert.equal(f.writes,step==="probe"?2:["launch","read"].includes(step)?0:1);
    }
    const f=mixed();
    f.beforePrompt=()=>{throw Error("unclassified "+secret);};
    await assert.rejects(f[method](),e=>e.message==="terminal failed" && !e.stack.includes(secret));
    assert.equal(f.calls.length,1);
  }
});

test("ordinary calls and reviews share a recipient queue in either order",async()=>{
  for(const first of ["ask","say"])for(const key of ["Peer2",id(2)]){
    const f=mixed(),held=gate(),resume=gate();
    f.replies=["busy"];
    f.pause=async()=>{held.open();await resume.wait;};
    const a=first==="ask"?f.ask(key):f.say();
    await held.wait;
    const b=first==="ask"?f.say():f.ask(key);
    assert.equal((await f.say(4)).kind,"submitted");
    await new Promise(resolve=>setImmediate(resolve));
    const before=f.inputs.map(x=>x.thread);
    resume.open();
    assert.deepEqual((await Promise.all([a,b])).map(x=>x.kind),["submitted","submitted"]);
    assert.deepEqual(before,[id(102),id(104)]);
    const heading=first==="ask"?"Review":"Message";
    assert.deepEqual(f.inputs.filter(x=>x.thread===id(102)).map(x=>x.text),
      [heading,heading,first==="ask"?"Message":"Review"].map(x=>"Peer3 · "+x));
  }
});

test("a delayed initial lookup cannot invert the two entry points or stall another colleague",async()=>{
  for (const first of ["ask","say"]) {
    const f=mixed(),resume=gate(),held=gate();
    f.beforeRead=async()=>{f.beforeRead=null;held.open();await resume.wait;};
    const a=first==="ask"?f.ask():f.say();
    await held.wait;
    const b=first==="ask"?f.say():f.ask();
    await f.say(4);
    await new Promise(resolve=>setImmediate(resolve));
    const before=f.inputs.map(x=>x.thread);
    resume.open();await Promise.all([a,b]);
    assert.deepEqual(before,[id(104)]);
    assert.deepEqual(f.inputs.slice(1).map(x=>x.text),
      (first==="ask"?["Review","Message"]:["Message","Review"]).map(x=>"Peer3 · "+x));
  }
});

test("a queued review checks its original version before requesting a terminal",async()=>{
  const f=mixed(),resume=gate(),held=gate();
  f.replies=["busy"];
  f.pause=async()=>{held.open();await resume.wait;};
  const a=f.say();
  await held.wait;
  const b=f.ask();
  await new Promise(resolve=>setImmediate(resolve));
  f.job.properties.version="v2";
  resume.open();
  assert.deepEqual((await Promise.all([a,b])).map(x=>x.kind),["changed","changed"]);
  assert.equal(f.calls.length,1);
});

test("a denied request also stops mixed calls already waiting on that route",async()=>{
  for(const first of ["ask","say"]){
    const f=mixed();f.blocked=true;
    const requests=first==="ask"?[f.ask(),f.say(),f.ask(id(2))]:[f.say(),f.ask(),f.say()];
    const result=await Promise.all(requests);
    assert.ok(result.every(r=>r.kind==="stopped" && r.detail==="denied"));
    assert.equal(f.calls.length,1);
    assert.equal(f.inputs.length,0);
  }
});

test("a transient rename cannot invert a pending name lookup and a later call to the same ID",async()=>{
  for(const newer of ["message","review-id","review-name"]) {
    const f=mixed(),resume=gate(),held=gate();
    f.beforeRead=async()=>{f.beforeRead=null;held.open();await resume.wait;};
    f.replies=["busy"];
    const first=f.ask();
    await held.wait;
    f.roster.items[0].title="Renamed";
    const next=newer==="message"?f.say():f.ask(newer==="review-id"?id(2):"Renamed","Later");
    assert.equal((await next).kind,"submitted");
    f.roster.items[0].title="Peer2";
    resume.open();
    assert.equal((await first).kind,"changed");
    assert.equal(f.inputs.length,2);
    assert.deepEqual(f.inputs[0],f.inputs[1]);
    assert.ok(f.inputs.every(v=>v.thread===id(102)&&v.text!=="Peer3 · Review"));
    // A freshly requested review can proceed after the conflict.
    assert.equal((await f.ask()).kind,"submitted");
    assert.equal(f.inputs.length,3);
  }
});

test("a reservation by stable ID keeps its place even if the display name changes",async()=>{
  const f=mixed(),resume=gate(),held=gate();
  f.beforeRead=async()=>{f.beforeRead=null;held.open();await resume.wait;};
  const first=f.ask(id(2));
  await held.wait;
  f.roster.items[0].title="Renamed";
  const later=f.say();
  await f.say(4);
  await new Promise(resolve=>setImmediate(resolve));
  resume.open();
  assert.deepEqual((await Promise.all([first,later])).map(v=>v.kind),["submitted","submitted"]);
  assert.deepEqual(f.inputs.map(x=>x.thread),[id(104),id(102),id(102)]);
  assert.deepEqual(f.inputs.map(x=>x.text),["Peer3 · Message","Peer3 · Review","Peer3 · Message"]);
});

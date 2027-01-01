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
function fixture() {
  let now=0;
  const Clock=class extends Date {static now(){return now;}};
  const factory=Function("Date","return "+bridge)(Clock);
  const f={calls:[],decisions:[],inputs:[],reads:[],delays:[],notices:[],replies:[],
    roster:{id:id(1),type:"collection",items:[member(2),member(3)]},
    job:{id:id(5),type:"collectionItem",properties:{status:"Назначена"},
      content:[{type:"text",id:id(6),markdown:"Current"}]}};
  f.io=factory({
    mcp__codex_apps__craft_craft_read:async({command})=>{
      f.reads.push(command);
      if(f.throttle){f.throttle=false;return {isError:true,content:[{type:"text",text:
        "McpServerError: Craft space request limit exceeded. Retry after 17 seconds."}]};}
      const records=[f.roster,f.job];
      return {content:command.split("; ").map(query=>{
        const value=records.find(x=>x.id===query.split(" ")[2]);assert.ok(value);
        return {type:"text",text:JSON.stringify({data:[value]})};
      })};
    },
    exec_command:async o=>{
      f.calls.push(o.cmd);f.decisions.push(o.justification);
      if(f.beforePrompt)f.beforePrompt();
      if(f.blocked)return {exit_code:1,output:"Approval rejected"};
      return {session_id:f.calls.length,output:"Сообщение в рабочий чат: "};
    },
    write_stdin:async o=>{
      if(o.chars==="\u0003")return {exit_code:1,output:""};
      const payload=JSON.parse(o.chars);f.inputs.push(payload);
      const result=f.replies.shift()??"accepted";
      if(f.live)return {session_id:o.session_id,output:"accepted\n"};
      return {exit_code:result==="accepted"?0:1,output:result+"\n"};
    }
  },{repo:"/example/craft",space:id(4),profile:["/example/ssh.conf","example-host","/example/bin/codex"],
     delay:async seconds=>{f.delays.push(seconds);if(f.pause)await f.pause(seconds);now+=1000*seconds;}});
  f.io.onBusy=task=>f.notices.push(task);
  return f;
}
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

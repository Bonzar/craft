import {test} from "node:test";
import {strict as assert} from "node:assert";
import {readFileSync} from "node:fs";

const makeQueue=Function("return "+readFileSync(new URL("../lib/work-queue.js",import.meta.url),"utf8"))();
const id=n=>"00000000-0000-0000-0000-"+String(n).padStart(12,"0");
const rel=n=>({relations:[{blockId:id(n)}]});
const link=n=>({title:"v1",reference:{blockId:id(n)}});
const ref=n=>"[x](block://"+id(n)+")";
const row=(n,status,fields={})=>({id:id(n),type:"collectionItem",properties:{
  status,owner:rel(3),assignee:rel(4),reviewer:rel(5),...fields
}});
const note=(n,...links)=>({id:id(n),type:"text",markdown:links.map(ref).join(" ")});
const material={result:link(21),version:"v1"};
const question=note(22,8,3,6,21);
const answer=note(23,6,22);
const scope={board:id(1),active:id(2),self:id(6),office:id(7),rule:id(8)};

function fixture(items,actor=6,notes=[]) {
  const q={...scope,self:id(actor)};
  const view={id:q.board,type:"collection",view:q.active,items};
  const office={id:q.office,type:"collectionItem",properties:{head:link(6)}};
  const person={id:q.self,type:"collectionItem",properties:{state:"Работает"}};
  const reads=[];
  const io={read:async requests=>{
    reads.push(requests);
    return requests.map(req=>{
      if (req.id===q.self) return person;
      if (req.id===q.office) return office;
      if (req.id===q.board) return view;
      const job=items.find(t=>t.id===req.id);
      assert.ok(job);
      return {...job,content:notes};
    });
  }};
  return {view,office,person,reads,q,io,run:()=>makeQueue(io,q)()};
}

test("a decision can be for the head without changing either assignment",async()=>{
  const f=fixture([row(11,"На решении",material)],6,[note(21),question]);
  const before=structuredClone(f.view);
  const result=await f.run();
  assert.deepEqual(result,[{task:id(11),kind:"question",source:id(22)}]);
  assert.deepEqual(f.view,before);
  assert.equal(f.reads.length,2);
  assert.equal(f.reads[0].find(b=>b.id===id(1)).view,id(2));
  assert.deepEqual(await fixture(f.view.items,4,[note(21),question]).run(),[]);
  f.office.properties.head=link(9);
  assert.deepEqual(await f.run(),[]);
});

test("the answer goes to the owner; ambiguous or stale material only invites inspection",async()=>{
  const jobs=[row(11,"На решении",material)];
  for(const actor of [6,3]) {
    const out=await fixture(jobs,actor,[note(21),question,answer]).run();
    assert.deepEqual(out,actor===3?[{task:id(11),kind:"answer",source:id(23)}]:[]);
    const open=await fixture(jobs,actor,[note(21),question]).run();
    assert.equal(open.length,actor===6?1:0);
  }
  for(const content of [[note(21),question,{...question,id:id(29)}],
      [note(21),question,answer,note(24,6,22)],[question]]) {
    const out=await fixture(jobs,6,content).run();
    assert.deepEqual(out,[{task:id(11),kind:"check"}]);
  }
  assert.deepEqual(await fixture(jobs,6,[note(21),note(22,8,3,6,26)]).run(),[]);
  assert.deepEqual(await fixture(jobs,6,[note(21),note(22,3,6,21)]).run(),[]);
});

test("a completed decision on this version cannot conceal the next request or its answer",async()=>{
  const jobs=[row(11,"На решении",material)];
  const old=[question,answer,note(24,3,23)];
  const other=[note(32,8,3,6,21),note(33,6,32),note(34,3,33)];
  const current=[note(42,8,3,6,21),note(43,6,42),note(44,3,43)];
  for(const order of ["old-first","latest-first","mixed"])for(const n of [1,2,3]){
    const active=current.slice(0,n);
    const body=[note(21),...old,...other,...active];
    if(order==="latest-first")body.reverse();
    if(order==="mixed")body.sort((a,b)=>a.id.at(-1).localeCompare(b.id.at(-1)));
    const before=structuredClone(body);
    for(const employee of [3,4,5,6]){
      const got=await fixture(jobs,employee,body).run();
      const expected=n===1&&employee===6?[{task:id(11),source:id(42),kind:"question"}]:
        n===2&&employee===3?[{task:id(11),source:id(43),kind:"answer"}]:[];
      assert.deepEqual(got,expected);
    }
    assert.deepEqual(body,before);
  }
});

test("a closed exchange never hides two remaining actions or an unclear author",async()=>{
  const jobs=[row(11,"На решении",material)];
  const done=[note(21),question,answer,note(24,3,23)];
  const open=note(31,8,3,6,21),another=note(32,8,3,6,21);
  for(const extra of [[another],[another,note(33,6,32)],[note(33,3,6,31)],
    [note(33,6,31),note(34,6,31)],[note(35,6,22)]]){
    for(const actor of [6,3]){
      const result=await fixture(jobs,actor,[...done,open,...extra]).run();
      assert.deepEqual(result,[{task:id(11),kind:"check"}]);
    }
  }
});

test("one reply mentioning another open question cannot settle both; the same holds for a shared action",async()=>{
  const jobs=[row(11,"На решении",material)];
  const other=note(32,8,3,6,21);
  const mixed={...answer,markdown:answer.markdown+" Остаётся открытым "+ref(32)};
  for(const order of ["ordered","reversed","mixed"])for(const actor of [3,6])
    for(const tail of [[mixed],[mixed,note(24,3,23)],
      [answer,note(33,6,32),note(34,3,23,33)],
      [mixed,note(35,6,22),note(24,3,23)]]){
      const body=[note(21),question,other,...tail];
      if(order==="reversed")body.reverse();
      if(order==="mixed")body.sort((a,b)=>a.id.at(-1).localeCompare(b.id.at(-1)));
      const out=await fixture(jobs,actor,body).run();
      assert.deepEqual(out,[{task:id(11),kind:"check"}]);
    }
});

test("a caller waiting on its own message sees the remaining question and later owner action",async()=>{
  const old=[question,answer,note(24,3,23)];
  const notes=[note(21),...old,note(32,8,3,6,21)];
  const jobs=[row(11,"На решении",material)],owner=fixture(jobs,3,notes),head=fixture(jobs,6,notes);
  const seen=[];
  const check=async f=>makeQueue(f.io,f.q).report(undefined,r=>seen.push(r.items));
  await check(head);await check(owner);
  notes.push(note(33,6,32));
  await check(head);await check(owner);
  notes.push(note(34,3,33));
  await check(head);await check(owner);
  assert.deepEqual(seen,[[{task:id(11),kind:"question",source:id(32)}],
    [{task:id(11),kind:"answer",source:id(33)}]]);
});

test("the question must identify its author, and its own links cannot count as a separate action",async()=>{
  const jobs=[row(11,"На решении",material)];
  for(const other of [note(32,5,8,3,6,21),note(32,8,5,3,6,21),note(32,3,8,6,21,23)]){
    const body=[note(21),question,answer,other];
    for(const employee of [3,6]){
      assert.deepEqual(await fixture(jobs,employee,body).run(),[{task:id(11),kind:"check"}]);
    }
  }
  const other={...note("ab",8,3,6,21),markdown:ref(8)+" · "+ref(3)+" · "+ref(6)+" "+ref(21)};
  const body=[note(21),other,note("cd",6,"AB")];
  assert.deepEqual(await fixture(jobs,3,body).run(),[{task:id(11),kind:"answer",source:id("cd")}]);
  body.push(note(50,3,"CD"));
  assert.deepEqual(await fixture(jobs,3,body).run(),[]);
});

test("only my actionable cards, in view order; no unrelated document content",async()=>{
  const work=[
    row(11,"В работе"),row(12,"Назначена"),
    row(13,"На проверке",material),row(14,"Ждём"),row(15,"Закрыта"),
    row(16,"В плане"),row(17,"На решении",material),
    row(18,"Назначена",{assignee:rel(9)}),
  ];
  const f=fixture(work,4);
  assert.deepEqual(await f.run(),[{task:id(11),kind:"current"},{task:id(12),kind:"assigned"}]);
  assert.deepEqual(f.reads.map(a=>a.length),[3]);
  assert.ok(f.reads[0].every(r=>r.depth<=1));
  const stranger=fixture(work,10);
  assert.deepEqual(await stranger.run(),[]);
  assert.equal(stranger.reads.length,1);
  const peer=fixture(work,5,[note(21)]);
  assert.deepEqual(await peer.run(),[{task:id(13),kind:"review",source:id(21)}]);
  assert.deepEqual(peer.reads[1].map(r=>r.id),[id(13)]);
  assert.deepEqual(await peer.run(),await peer.run());
  peer.person.properties.state="Архив";
  await assert.rejects(peer.run,/inactive/);
});

test("a signed review can precede a status update; historical reviews do not count",async()=>{
  const r=note(26,5,21),old=note(27,5,24);
  for (const add of [{},{review:link(26)}]) {
    const jobs=[row(11,"На проверке",{...material,...add})];
    assert.deepEqual(await fixture(jobs,5,[old,note(21),r]).run(),[]);
    assert.deepEqual(await fixture(jobs,3,[old,note(21),r]).run(),
      [{task:id(11),kind:"decision",source:id(26)}]);
  }
  assert.equal((await fixture([row(11,"На проверке",material)],5,[old,note(21)]).run())[0].kind,"review");
  const missing=fixture([row(11,"На проверке",{...material,review:link(26)})],5,[note(21)]);
  assert.deepEqual(await missing.run(),[{task:id(11),kind:"check"}]);
});

test("fail closed on a different view, stale row, missing head or duplicate records",async()=>{
  const jobs=[row(11,"На решении",material)];
  for(const change of [
    f=>f.view.view=id(14), f=>f.view.items=f.view.items.concat(f.view.items),
    f=>f.office.properties.head=null, f=>f.person.id=id(17), f=>f.q.self="bad"
  ]) {
    const f=fixture(jobs,6,[note(21),question]);
    change(f); await assert.rejects(async()=>f.run());
  }
  const f=fixture(jobs,6,[note(21),question]);
  const read=f.io.read;
  f.io.read=async batch=>{
    const z=structuredClone(await read(batch));
    if(batch[0].id===id(11)) z[0].properties.version="v2";
    return z;
  };
  await assert.rejects(f.run,/changed/);
});

test("a mention or quoted text cannot sign for anyone, and obsolete work falls away",async()=>{
  const jobs=[row(11,"На решении",material)], mention=note(25,3,6,22);
  const done=[note(21),question,answer,note(24,3,23)];
  for(const n of [3,6]) {
    assert.deepEqual(await fixture(jobs,n,done).run(),[]);
    const suspect=await fixture(jobs,n,[note(21),question,mention]).run();
    assert.deepEqual(suspect,[{task:id(11),kind:"check"}]);
  }
  for(const markdown of ["> "+question.markdown,"\x60"+question.markdown+"\x60"]) {
    const f=fixture(jobs,6,[note(21),{...question,markdown}]);
    assert.deepEqual(await f.run(),[]);
  }
  const peer=fixture([row(11,"На проверке",material)],5,[note(21)]);
  assert.deepEqual(await makeQueue(peer.io,peer.q)(id(11)),[]);
  assert.equal(peer.reads.length,1);
});

test("an active caller can discover unrelated work between retries and keep the original message",async()=>{
  const review=Function("return "+readFileSync(new URL("../lib/review.js",import.meta.url),"utf8"))();
  const run=fixture([],4,[note(21),question]);
  const job={...row(11,"На проверке",material),title:"Result",
    metadata:{lastModifiedAt:"2026-01-01T00:00:00Z"},content:[{...note(21),markdown:"v1"}]};
  const members=[3,4,5].map(n=>({id:id(n),type:"collectionItem",title:"Peer"+n,
    properties:{state:"Работает",availability:"Принимает задачи",reviews:rel(11)},
    content:[{markdown:"[Написать в рабочий чат](https://chatgpt.com/local/"+id(n+40)+")"}]}));
  const config={...run.q,staff:id(16)};
  const ops=[],attempts=[];
  const port={
    read:async()=>structuredClone([job,{id:id(16),type:"collection",items:members},
      {...run.view,items:[job]}]),
    write:async data=>{
      attempts.push(data);
      if(attempts.length===1) {
        run.view.items.push(row(12,"Назначена"));
        return {kind:"busy",retryAfter:30};
      }
      return {kind:"accepted"};
    },
    delay:async n=>{ops.push(n);return n*1000;},
    onBusy:async task=>ops.push([task,await makeQueue(run.io,run.q)(task)])
  };
  const input={task:id(11),reviewer:"Peer5",question:"Is the total correct?"};
  assert.deepEqual(await review(port,config)(input,"submit"),{kind:"submitted"});
  assert.deepEqual(ops,[[id(11),[{task:id(12),kind:"assigned"}]],30]);
  assert.equal(attempts.length,2);
  assert.deepEqual(attempts[0],attempts[1]);
});

test("a failed optional read is visible, never an empty list or permission to send",async()=>{
  const f=fixture([row(11,"Назначена")],4),events=[];
  const inspect=makeQueue(f.io,f.q);
  const read=f.io.read;
  f.io.read=async()=>{throw Error("private service data")};
  await assert.rejects(inspect,/private service data/);
  await inspect.report(id(12),v=>events.push(v));
  assert.deepEqual(events,[{kind:"queue-unavailable"}]);
  f.io.read=read;
  await inspect.report(id(12),v=>events.push(v));
  assert.deepEqual(events[1],{kind:"queue",items:[{task:id(11),kind:"assigned"}]});
});

test("the next read uses current ownership; an aid for one caller does not claim a card",async()=>{
  const f=fixture([row(11,"Назначена")],4);
  const inspect=makeQueue(f.io,f.q),out=[];
  await inspect.report(id(12),v=>out.push(v));
  f.view.items[0].properties.assignee=rel(5);
  assert.deepEqual(await inspect(),[]);
  await inspect.report(id(12),v=>out.push(v));
  assert.equal(out.length,1);
  assert.equal(f.view.items[0].properties.status,"Назначена");
});

test("a late reassignment during a rejection cannot launch another attempt",async()=>{
  const review=Function("return "+readFileSync(new URL("../lib/review.js",import.meta.url),"utf8"))();
  const job={...row(11,"На проверке",material),title:"Result",
    metadata:{lastModifiedAt:"2026-01-01T00:00:00Z"},content:[{...note(21),markdown:"v1"}]};
  const members=[3,4,5,6].map(n=>({id:id(n),type:"collectionItem",title:"Peer"+n,
    properties:{state:"Работает",availability:"Принимает задачи",reviews:rel(11)},
    content:[{markdown:"[Написать в рабочий чат](https://chatgpt.com/local/"+id(n+40)+")"}]}));
  const config={...scope,self:id(4),staff:id(16)};
  let calls=0;
  const io={
    read:async()=>structuredClone([job,{id:id(16),type:"collection",items:members},
      {id:id(1),type:"collection",view:id(2),items:[job]}]),
    write:async()=>{assert.equal(++calls,1);return {kind:"busy"};},
    delay:async n=>n*1000,
    onBusy:async()=>{job.properties.reviewer=rel(6);}
  };
  const input={task:id(11),reviewer:"Peer5",question:"Check?"};
  assert.deepEqual(await review(io,config)(input,"submit"),{kind:"changed",detail:"before-retry"});
});

test("busy notifications through the real reader keep view order beyond three detailed cards",async()=>{
  const toolsFor=Function("return "+readFileSync(new URL("../lib/review-tools.js",import.meta.url),"utf8"))();
  for(const count of [0,1,3,4,5,6,9,10,14]) {
    const reviews=Array.from({length:count},(_,i)=>row(100+i,"На проверке",{
      result:link(200+i),version:"v"+i
    }));
    const jobs=[row(11,"Назначена",{assignee:rel(5)}),row(12,"На проверке",material),
      ...reviews.slice(0,2),row(13,"В работе",{assignee:rel(5)}),...reviews.slice(2)];
    const f=fixture(jobs,5);
    const rows=jobs.map(job=>({...job,title:"Case"}));
    const details=reviews.map((job,i)=>({...job,content:[note(200+i)]}));
    const books=new Map([f.person,f.office,...details].map(b=>[b.id,b]));
    const calls=[],events=[];
    const io=toolsFor({
      mcp__codex_apps__craft_craft_read({command}) {
        const group=command.split("; ");
        calls.push(group);
        return {content:group.map(part=>{
          if(part.startsWith("collections items-get ")) return {type:"text",
            text:"Collection: Board <"+scope.board+">\nItems: "+jobs.length+"\nFormat: markdown\n\n"+JSON.stringify(rows)};
          const b=books.get(part.split(" ")[2]);
          assert.ok(b);
          return {type:"text",text:JSON.stringify({data:[b]})};
        })};
      }
    });
    const pending=makeQueue(io,f.q);
    io.onBusy=task=>pending.report(task,msg=>events.push(msg));
    await io.onBusy(id(12));
    const check=reviews.map((r,i)=>({task:r.id,kind:"review",source:id(200+i)}));
    assert.deepEqual(events,[{kind:"queue",items:[{task:id(11),kind:"assigned"},
      ...check.slice(0,2),{task:id(13),kind:"current"},...check.slice(2)]}],"reviews "+count);
    assert.equal(calls.length,1+Math.ceil(count/3));
    assert.ok(calls.every(group=>group.length<=3));
    assert.deepEqual(calls.slice(1).flat().map(query=>query.split(" ")[2]),reviews.map(b=>b.id));
  }
});

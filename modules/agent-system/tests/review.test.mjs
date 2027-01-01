import {strict as assert} from "node:assert";
import {readFileSync} from "node:fs";
import {test} from "node:test";

const makeReview = Function("return " + readFileSync(new URL("../lib/review.js", import.meta.url), "utf8"))();
const id = n => "00000000-0000-0000-0000-" + n.toString(16).padStart(12, "0");
const relation = (n, title = "Старое имя") => ({relations: [{blockId: id(n), title}]});
const link = (n, title) => ({title, reference: {blockId: id(n)}});
const stamp = "2026-12-30T19:34:05.000+03:00";
const snapshot = "1." + "a".repeat(64);
const scope = {board: id(1), staff: id(2), self: id(3)};
const request = {task: id(5), result: id(6), reviewer: "Проверяющий",
  question: "Проверь расчёт на выходных. Где расходится сумма?"};
const version = "Расчёт · v1";

function person(n, title) {
  return {id: id(n), type: "collectionItem", title,
    properties: {state: "Работает", availability: "Принимает задачи"},
    content: [{id: id(100+n), type:"text",
      markdown: "[Написать в рабочий чат](https://chatgpt.com/local/" + id(20+n) + ")"}]};
}
function fixture() {
  const job = {id: request.task, type:"collectionItem", title:"Посчитать время",
    properties:{status:"На проверке", owner:relation(3), assignee:relation(3), priority:"Обычный",
      next:request.question, started:"2026-12-29",reviewer:relation(4),version,result:link(6,version)},
    metadata: {lastModifiedAt:stamp},
    content: [{id:id(9), type:"text", markdown:"Основание"}, {id:id(6), type:"page", markdown:version,
      content:[{id:id(7), type:"text", markdown:"Ответ — 12 часов."}]}]};
  const people = [person(3, "Автор"), person(4, "Проверяющий"), person(8, "Заказчик")];
  const staff = {id:scope.staff,type:"collection",items:people};
  const log = [];
  const f = {job,staff,people,log,patches:[],status:[],sent:[],waits:[]};
  people[1].properties.reviews=relation(5,job.title);
  const io = f.io = {
    async read(queries) {
      log.push(queries.map(q=>q.id));
      const row = {...job};
      delete row.content;
      const board = {type:"collection",id:scope.board,items:[row]};
      f.onRead?.(log.length,board);
      return structuredClone(queries.map(q=>[staff,job,board,...people].find(x=>x.id===q.id)));
    },
    async save(update) { f.patches.push(update); throw Error("unexpected mutation"); },
    async outcome() { return {kind:"ready"}; },
    async status(route) {
      f.status.push(route);
      f.onStatus?.();
      return f.statuses?.shift() ?? {kind:"ready",snapshot};
    },
    async write(route) {
      f.sent.push(route);
      return f.replies?.shift() ?? {kind:"deliver"};
    },
    async delay(s) {f.waits.push(s); f.onDelay?.();}
  };
  f.run = (arg=request,mode="submit") => makeReview(io,scope)(arg,mode);
  return f;
}

test("one published result, verified reverse link and a single handover", async()=>{
  const f=fixture();
  const reply=await f.run();
  assert.equal(reply.kind,"submitted");
  assert.equal(f.patches.length,0);
  assert.equal(f.sent.length,1);
  assert.deepEqual(f.sent[0], {target:id(24),sender:id(23),owner:id(23),card:id(5),source:id(6),
    revision:stamp,snapshot,version,question:request.question,repeat:false});
  assert.equal(f.log.length,2);
  assert.equal(f.status.length,1);
  assert.equal(JSON.stringify(reply).includes(id(24)),false);
  assert.equal(JSON.stringify(reply).includes(request.question),false);
});

test("by default a preview does not call the messenger or edit anything",async()=>{
  const f=fixture();
  assert.equal((await makeReview(f.io,scope)(request)).kind,"preview");
  assert.equal(f.log.length,1);
  assert.deepEqual([f.patches.length,f.status.length,f.sent.length],[0,0,0]);
});

test("ineligible, ambiguous or obsolete assignments have no effects",async()=>{
  for (const edit of [
    f=>f.job.properties.status="Отменена", f=>f.job.properties.status="Закрыта",
    f=>f.job.properties.status="Ждём", f=>f.job.properties.assignee=relation(8),
    f=>f.job.properties.owner=relation(4), f=>f.job.properties.owner=null,
    f=>f.job.properties.owner.relations.push({blockId:id(8)}),
    f=>f.job.properties.reviewer=relation(8),
    f=>f.people[1].properties.availability="По согласованию",
    f=>f.people[1].properties.state="Завершил работу",
    f=>f.people[2].content=f.people[1].content,
    f=>f.people[1].content.push(...f.people[1].content),
    f=>f.people[1].content=[], f=>f.people[1].content[0].markdown="Чат перенесён",
    f=>f.people[2].title="Проверяющий",
    f=>f.people[1].id=id(8),
    f=>f.job.content[1].content=[],
    f=>f.job.content.push({id:id(24),type:"text",markdown:"Уже ответил"}),
    f=>f.job.metadata.lastModifiedAt="yesterday",
    f=>delete f.job.properties.version, f=>delete f.job.properties.result,
    f=>delete f.job.properties.reviewer,
    f=>f.job.properties.result=link(9,"Старый результат"),
    f=>f.job.properties.review=link(9,"Готовое заключение"),
    f=>f.onRead=(_,board)=>board.items=[],
    f=>f.onRead=(_,board)=>board.items.push({...f.job}),
    f=>f.onRead=(_,board)=>board.items[0]={...f.job,properties:{...f.job.properties,status:"На решении"}}
  ]) {
    const f=fixture();edit(f);
    const out=await f.run();
    assert.notEqual(out.kind,"submitted",String(edit));
    assert.deepEqual([f.patches.length,f.status.length,f.sent.length],[0,0,0],String(edit));
  }
});
test("the owner of a delegated decision comes from the task",async()=>{
  const f=fixture(); f.job.properties.owner=relation(8);
  assert.equal((await f.run({...request,decisionBy:"Заказчик"})).kind,"submitted");
  assert.equal(f.sent[0].owner,id(28));
  const g=fixture();
  assert.notEqual((await g.run({...request,decisionBy:"Заказчик"})).kind,"submitted");
  assert.equal(g.patches.length,0);
});

test("the default check does not publish an unfinished assignment",async()=>{
  for(const field of ["result","version","reviewer"]) {
    const f=fixture();
    delete f.job.properties[field];
    assert.notEqual((await f.run()).kind,"submitted");
    assert.deepEqual([f.patches,f.status,f.sent],[[],[],[]]);
  }
});
test("do not send if the published task changes while requesting a route",async()=>{
  for (const change of [
    f=>f.job.properties.reviewer=relation(8),
    f=>f.job.properties.owner=relation(8),
    f=>f.job.properties.status="На решении",
    f=>f.job.properties.result=link(7,version),
    f=>f.job.properties.next="Другая просьба",
    f=>f.job.properties.priority="Важно",
    f=>f.job.content[1].content[0].markdown="13 часов",
    f=>delete f.people[1].properties.reviews,
    f=>f.people[1].properties.reviews=relation(7),
    f=>f.job.metadata.lastModifiedAt="",
  ]) {
    const f=fixture();f.onStatus=()=>change(f);await f.run();
    assert.equal(f.patches.length,0);
    assert.equal(f.sent.length,0,String(change));
  }
});
test("the last live read sees a changed answer, reviewer or working address",async()=>{
  for (const change of [f=>f.job.properties.review=link(7,"Вывод"),
    f=>f.job.content.push({id:id(12),type:"text",markdown:"Проверил"}),
    f=>f.job.properties.reviewer=relation(8),
    f=>f.people[1].content=person(14,"замена").content,
    f=>f.job.metadata.lastModifiedAt="2026-12-30T19:36:15Z",
    f=>f.people[0].properties.state="Завершил работу"]) {
    const f=fixture();f.onStatus=()=>change(f);await f.run();
    assert.equal(f.sent.length,0,String(change));
  }
});
test("a retry keeps task, author, result and version and checks progress first",async()=>{
  const f=fixture();f.replies=[{kind:"uncertain"},{kind:"uncertain"},{kind:"deliver"}];
  assert.equal((await f.run()).kind,"submitted");
  assert.equal(f.patches.length,0);
  assert.deepEqual(f.waits,[5,10]);
  assert.deepEqual(f.sent.map(p=>p.repeat),[false,true,true]);
  assert.deepEqual(f.sent[1],{...f.sent[0],repeat:true});
  const g=fixture();g.replies=[{kind:"uncertain"}];
  g.onDelay=()=>g.job.properties.review=link(7,"Ответ");
  assert.notEqual((await g.run()).kind,"submitted");
  assert.equal(g.patches.length,0);
  assert.equal(g.sent.length,1);
});
test("each retry explains only the checked evidence, never a caller claim",async()=>{
  const f=fixture(), facts=[];
  const submit=f.io.write;
  f.io.write=(route,history)=>{facts.push(history);return submit(route);};
  f.replies=[{kind:"uncertain"},{kind:"busy"},{kind:"deliver"}];
  const outcomes=["uncertain","accepted"];
  f.io.outcome=async()=>({kind:outcomes.shift()});
  await f.run({...request,previous:"accepted",journal:"injected"});
  assert.deepEqual(facts,[undefined,{attempt:"uncertain",journal:"uncertain"},
    {attempt:"busy",journal:"accepted"}]);
  assert.equal(f.sent[0].question,f.sent[2].question);
});

test("a lost journal read never reuses the previous attempt or its shorter wait",async()=>{
  for (const recovery of ["started","denied","changed"]) {
    const f=fixture(), facts=[], calls=[];
    f.replies=[{kind:"uncertain"},{kind:"started"},{kind:"deliver"}];
    const submit=f.io.write;
    f.io.write=(route,history)=>{facts.push(history);calls.push("write");return submit(route);};
    f.io.delay=async s=>{f.waits.push(s);return s*1000+4;};
    const signals=["uncertain","disconnected",recovery];
    f.io.outcome=async()=>{
      const kind=signals.shift();
      calls.push(kind);
      if(kind==="changed") f.job.properties.review=link(7,"Ответ");
      return {kind:kind==="changed"?"started":kind};
    };
    const result=await f.run();
    assert.deepEqual(calls.slice(0,5),["write","uncertain","write","disconnected",recovery]);
    assert.deepEqual(f.waits,[5,10,20]);
    assert.equal(result.kind,recovery==="started"?"submitted":recovery==="denied"?"stopped":"changed");
    if (recovery==="started") {
      assert.deepEqual(facts[2],{attempt:"started",journal:"started",required:10,elapsed:10004,
        readFailures:1,readWait:20004});
      assert.equal(f.sent[2].version,version);
    } else assert.equal(f.sent.length,2);
    assert.equal(f.patches.length,0);
  }
});

test("a lost read after deliver can confirm this reservation without another message",async()=>{
  for (const replies of [["accepted"],["disconnected","accepted"],["disconnected","disconnected","accepted"]]) {
    const f=fixture(),count=replies.length;
    f.replies=[{kind:"disconnected",afterDeliver:true}];
    f.statuses=[{kind:"ready",snapshot},{kind:"recorded",snapshot:"2."+"c".repeat(64)}];
    f.io.outcome=async()=>({kind:replies.shift()});
    const run=makeReview(f.io,scope);
    assert.equal((await run(request,"submit")).kind,"submitted");
    assert.deepEqual(f.waits,[5,10,20].slice(0,count));
    assert.equal(f.sent.length,1);
    assert.equal(f.status[1].repeat,false);
    f.statuses.push({kind:"recorded",snapshot:"2."+"c".repeat(64)});
    assert.equal((await run(request,"submit")).kind,"recorded");
    assert.equal(f.sent.length,1);
  }
});

test("late acceptance must be for this reservation and a still-current request",async()=>{
  for (const why of ["old","newer","ready","denied","changed","journal","lookup"]) {
    const f=fixture(),calls=[],facts=[],submit=f.io.write;
    f.io.write=(r,h)=>{facts.push(h);return submit(r);};
    f.replies=[{kind:"disconnected",afterDeliver:true},{kind:"deliver"}];
    const ticket=n=>({kind:"recorded",snapshot:n+"."+"c".repeat(64)});
    const mark={old:ticket(1),newer:ticket(3),ready:{kind:"ready",snapshot},denied:{kind:"denied"},
      changed:ticket(2),journal:ticket(2),lookup:{kind:"disconnected"}}[why];
    f.statuses=[{kind:"ready",snapshot},mark];
    if (why==="lookup") f.statuses.push(ticket(2));
    f.io.outcome=async()=>{
      if(why==="changed") f.job.properties.review=link(7,"Ответ");
      calls.push("read");
      return {kind:why==="journal"?"denied":"accepted"};
    };
    const out=await f.run();
    const retry=["old","newer","ready"].includes(why);
    assert.equal(out.kind,why==="changed"?"changed":["denied","journal"].includes(why)?"stopped":"submitted");
    assert.equal(f.sent.length,retry?2:1);
    if(retry) assert.deepEqual(facts[1],{attempt:"deliver",journal:"accepted",readFailures:1});
    if(why==="lookup") assert.deepEqual(f.waits,[5,10]);
    if(why==="journal") assert.equal(f.status.length,1);
  }
});

test("all interrupted reads after deliver are counted before a justified retry",async()=>{
  const f=fixture(),facts=[],submit=f.io.write;
  f.io.write=(r,h)=>{facts.push(h);return submit(r);};
  f.io.delay=async s=>{f.waits.push(s);return s*1000+3;};
  f.replies=[{kind:"disconnected",afterDeliver:true},{kind:"deliver"}];
  const signals=["disconnected","disconnected","uncertain"];
  f.io.outcome=async()=>({kind:signals.shift()});
  assert.equal((await f.run()).kind,"submitted");
  assert.deepEqual(f.waits,[5,10,20]);
  assert.deepEqual(facts,[undefined,{attempt:"deliver",journal:"uncertain",required:5,elapsed:5003,
    readFailures:3,readWait:30006}]);
});

test("a new verdict while the journal is offline ends a retry without a send",async()=>{
  const f=fixture(), facts=[];
  f.replies=[{kind:"started"}];
  f.io.outcome=async()=>{facts.push("read");return {kind:"disconnected"};};
  f.onDelay=()=>{if(f.waits.length===2) f.job.properties.review=link(7,"Ответ");};
  assert.equal((await f.run()).kind,"changed");
  assert.deepEqual(facts,["read"]);
  assert.equal(f.sent.length,1);
});

test("a receipt of unknown scope is reported as such during a new review",async()=>{
  const f=fixture(), checks=[], capture=f.io.status;
  f.statuses=[{kind:"recorded",snapshot}];
  f.io.status=(r,context)=>{checks.push(context);return capture(r);};
  f.io.outcome=async()=>({kind:"accepted"});
  assert.equal((await f.run()).kind,"submitted");
  assert.deepEqual(checks,[undefined,{attempt:"recorded",journal:"accepted"}]);
});

test("a refused retry reaches the operator without another tool call",async()=>{
  const f=fixture();
  f.io.write=async r=>{
    f.sent.push(r);
    if (r.repeat) throw Error("auto review denied");
    return {kind:"uncertain"};
  };
  await assert.rejects(()=>f.run(),/auto review denied/);
  assert.deepEqual(f.waits,[5]);
  assert.equal(f.sent.length,2);
  assert.equal(f.status.length,2);
});

test("report measured waits only after the elapsed minimum and a fresh read",async()=>{
  for(const measured of [4999,5000,5249,-1,NaN]) {
    const f=fixture(),seen=[];
    f.io.delay=async s=>{ assert.equal(s,5); return measured; };
    f.io.outcome=async()=>({kind:"uncertain"});
    f.io.write=async (r,context)=>{
      seen.push(context);
      return {kind:r.repeat?"deliver":"uncertain"};
    };
    const reply=await f.run();
    if (measured>=5000) {
      assert.equal(reply.kind,"submitted");
      assert.deepEqual(seen[1],{attempt:"uncertain",journal:"uncertain",elapsed:measured,required:5});
    } else {
      assert.equal(reply.kind,"unconfirmed");
      assert.equal(seen.length,1);
    }
  }
});

test("a cold start with a prior uncertain result still waits before writing",async()=>{
  for(const moved of [false,true]) {
    const f=fixture();
    f.statuses=[{kind:"uncertain"}];
    f.io.outcome=async()=>({kind:"uncertain"});
    if (moved) f.onDelay=()=>f.job.properties.reviewer=relation(8);
    const reply=await f.run();
    assert.deepEqual(f.waits,[5]);
    assert.equal(f.sent.length,moved?0:1);
    if (!moved) assert.equal(f.sent[0].repeat,true);
    assert.equal(reply.kind,moved?"changed":"submitted");
  }
});

test("no attempt after denial, a pause, malformed signal or missing snapshot",async()=>{
  for(const status of [{kind:"denied"},{kind:"paused"},{kind:"unavailable"},{kind:"ready"},
    {kind:"ready",snapshot:"not a snapshot"},{kind:"unexpected"}]) {
    const f=fixture();f.statuses=[status];await f.run();
    assert.deepEqual([f.patches.length,f.sent.length,f.waits.length],[0,0,0]);
  }
});

test("allow a delayed reverse link once without mutating either side",async()=>{
  for(const delayed of [true,false]){
    const f=fixture();
    delete f.people[1].properties.reviews;
    if(delayed) f.onDelay=()=>f.people[1].properties.reviews=relation(5);
    const report=await f.run();
    assert.equal(report.kind,delayed?"submitted":"unconfirmed");
    assert.deepEqual(f.waits,[2]);
    assert.equal(f.patches.length,0);
    assert.equal(f.sent.length,Number(delayed));
  }
});
test("a delayed reverse link alone cannot authorize a different approval",async()=>{
  const f=fixture();
  delete f.people[1].properties.reviews;
  f.onDelay=()=>{
    f.people[1].properties.reviews=relation(5);
    f.job.properties.owner=relation(8);
  };
  assert.notEqual((await f.run()).kind,"submitted");
  assert.equal(f.patches.length,0);
  assert.equal(f.sent.length,0);
});
test("only the exact result can be resumed and the first committed review wins",async()=>{
  for(const op of ["denied","paused","cancelled","unavailable"]) {
    const f=fixture(); f.statuses=[{kind:op}];
    const report=await f.run();
    assert.equal(report.kind,"stopped");assert.equal(f.sent.length,0);
  }
  for (const fact of ["accepted","started","denied","unknown","uncertain"]) {
    const f=fixture();
    f.statuses=[{kind:"recorded",snapshot}];
    f.io.outcome=async()=>({kind:fact});
    const answer=await f.run();
    const repeated=["accepted","unknown","uncertain","started"].includes(fact);
    assert.equal(answer.kind,repeated?"submitted":fact==="denied"?"stopped":"recorded");
    assert.equal(f.patches.length,0);
    assert.equal(f.sent.length,Number(repeated));
    if(repeated)assert.equal(f.sent[0].repeat,true);
  }
});
test("no message if an answer has arrived or conditions have changed",async()=>{
  const f=fixture();f.onStatus=()=>f.job.properties.next="Проверить другое.";
  assert.equal((await f.run()).kind,"changed");assert.equal(f.status.length,1);
  const g=fixture();g.job.content.push({id:id(47),type:"text",markdown:"Принято"});
  assert.equal((await g.run()).kind,"changed");assert.equal(g.sent.length,0);
});

test("reject an unsendable question before changing a live assignment",async()=>{
  for(const question of ["/stop","@1.block","www.example.org","<пример>","текст [1]","a\u00a0b",
    "ссылка\tздесь","другое\u2028дело","x; y","x\u200by","-ключ","x\u001by","x\u202ey"]){
    const f=fixture();
    const report=await f.run({...request,question});
    assert.equal(report.kind,"invalid",question);
    assert.equal(f.patches.length+f.sent.length+f.log.length,0);
  }
});

test("an unavailable write can be retried only after a change of ticket",async()=>{
  for(const updated of [true,false]){
    const f=fixture();
    f.statuses=[{kind:"ready",snapshot},{kind:"ready",snapshot:updated?"2."+"b".repeat(64):snapshot}];
    f.replies=[{kind:"unavailable"}];
    const report=await f.run();
    assert.equal(report.kind,updated?"submitted":"stopped");
    assert.deepEqual(f.waits,[5]);
    assert.equal(f.sent.length,updated?2:1);
    assert.equal(f.patches.length,0);
    assert.deepEqual(f.status.map(r=>r.repeat),[false,false]);
  }
  const g=fixture();
  g.replies=[{kind:"unavailable"}];
  g.onDelay=()=>g.job.properties.review=link(7,"Ответ");
  assert.equal((await g.run()).kind,"changed");
  assert.equal(g.sent.length,1);
});

test("the legacy journal can stop a retry for a refusal, never confirm a different request",async()=>{
  for(const signal of ["accepted","started","denied","unknown","uncertain","ready","not_sent"]){
    const f=fixture();
    f.replies=[{kind:"uncertain"}];
    f.io.outcome=async r=>{
      assert.equal(r.source,request.result);
      return {kind:signal};
    };
    const report=await f.run();
    const done=signal==="denied";
    assert.equal(f.sent.length,done?1:2,signal);
    assert.equal(report.kind,done?"stopped":"submitted");
    assert.equal(f.patches.length,0);
  }
});

test("a busy destination is retried with a capped delay, except for a real reciprocal request",async()=>{
  const f=fixture();
  f.replies=Array.from({length:6},()=>({kind:"busy yield"}));
  assert.equal((await f.run()).kind,"submitted");
  assert.deepEqual(f.waits,[5,10,20,40,60,60]);
  assert.equal(f.sent.length,7);
  const g=fixture();
  g.replies=[{kind:"busy yield"}];
  g.onRead=(i,board)=>{
    if (i>2)board.items.push({id:id(101),type:"collectionItem",properties:{
      owner:relation(4),assignee:relation(4),reviewer:relation(3),
      status:"На проверке",result:link(63,"Отчёт")}});
  };
  const reply=await g.run();
  assert.deepEqual(reply,{kind:"pending",detail:id(101)});
  assert.equal(g.sent.length,1);
  assert.equal(g.patches.length,0);
});

test("task, colleague and question suffice for a published result",async()=>{
  const {result,...short}=request;
  {
    const f=fixture();

    const answer=await f.run(short);
    assert.equal(answer.kind,"submitted");
    assert.equal(f.sent[0].source,result);
    assert.equal(f.patches.length,0);
  }
  const g=fixture();
  g.job.content.unshift({...g.job.content[1],id:id(11),markdown:"Иной расчёт"});
  assert.equal((await g.run(short)).kind,"submitted");
  assert.equal(g.sent[0].source, result);
  assert.equal(g.patches.length,0);
  const k=fixture();
  k.job.content[1].id=k.job.id;
  assert.equal((await k.run(short)).kind,"changed");
  assert.equal(k.patches.length,0);
  const m=fixture();
  assert.equal((await m.run({...short,result:""})).kind,"invalid");
  assert.equal(m.log.length,0);
});

test("a matching row in the current active view needs no archive or second timestamp",async()=>{
  for (const mismatch of ["none","view","properties","title","missing"]){
    const f=fixture(),active=id(88);
    const read=f.io.read;
    f.io.read=async qs=>{
      const r=await read(qs);
      if(r.length===3){
        assert.equal(qs[2].view,active);
        r[2].view=mismatch==="view"?id(89):active;
        delete r[2].items[0].metadata;
        if(mismatch==="properties")r[2].items[0].properties={};
        if(mismatch==="title")r[2].items[0].title="Старая задача";
        if(mismatch==="missing")r[2].items=[];
      }
      return r;
    };
    const result=await makeReview(f.io,{...scope,active})(request,"submit");
    assert.equal(result.kind,mismatch==="none"?"submitted":"changed");
    assert.equal(f.sent.length,Number(mismatch==="none"));
  }
});
test("preserve a named result link and its separate version, including a short written result",async()=>{
  for(const kind of ["page","text","code"]){
    const f=fixture();
    const title="Проверяемый расчёт",version="Отчёт · 2.5";
    const page=f.job.content.at(-1);
    page.type=kind;
    if(kind!=="page") {
      delete page.content;
      if(kind==="text")page.markdown="Текст расчёта";
      else {delete page.markdown;page.rawCode="1+1";}
    }
    f.job.properties.result=link(6,title);f.job.properties.version=version;

    const result=await f.run();
    assert.equal(result.kind,"submitted");
    assert.equal(f.job.properties.version,version);
    assert.deepEqual(f.job.properties.result,link(6,title));
    assert.equal(f.sent.length,1);
  }
  const g=fixture();
  g.onStatus=()=>g.job.properties.version="Иная";
  assert.notEqual((await g.run()).kind,"submitted");
  assert.equal(g.sent.length,0);
  const h=fixture();h.job.content.at(-1).markdown="Обсуждение, версия не выбрана";
  delete h.job.properties.version;
  const {result,...without}=request;
  assert.equal((await h.run(without)).kind,"changed");
  assert.equal(h.patches.length,0);
});


// Receipts for a discussion or a previous revision are intentionally
// indistinguishable in an old journal. Neither proves this submission.
test("a prior accepted discussion must not suppress a busy review", async()=>{
  const f=fixture();

  f.replies=[{kind:"busy"}];
  f.io.outcome=async()=>({kind:"accepted"});
  const result=await f.run();
  assert.equal(result.kind,"submitted");
  assert.equal(f.sent.length,2);
  assert.equal(f.sent.at(-1).repeat,true);
  assert.deepEqual(f.waits,[5]);
});

test("new revision with an old receipt must start the selected review",async()=>{
  const f=fixture();

  f.statuses=[{kind:"recorded",snapshot}];
  f.io.outcome=async()=>({kind:"accepted"});
  f.job.metadata.lastModifiedAt="2026-12-30T21:00:00Z";
  f.job.properties.next="Изменилась цена. Что теперь?";
  const request2={...request,question:f.job.properties.next};
  const result=await f.run(request2);
  assert.equal(result.kind,"submitted");
  assert.equal(f.sent.length,1);
  assert.equal(f.sent[0].repeat,true);
  assert.equal(f.sent[0].question,request2.question);
  assert.equal(f.sent[0].revision,f.job.metadata.lastModifiedAt);
});

test("a concurrent reviewer change cancels the transition without overwriting anyone",async()=>{
  const f=fixture();
  Object.assign(f.job.properties,{reviewer:relation(4),version,result:link(6,version)});
  const read=f.io.read;
  let calls=0;
  f.io.read=async qs=>{
    const answer=await read(qs);
    if(++calls===1){
      f.job.properties.reviewer=relation(8);
      f.job.metadata.lastModifiedAt="2026-12-30T21:00:00Z";
    }
    return answer;
  };
  const report=await f.run();
  assert.equal(report.kind,"changed");
  assert.deepEqual(f.job.properties.reviewer,relation(8));
  assert.deepEqual([f.patches.length,f.sent.length],[0,0]);
});

test("a filename, a version-like suffix or a lone appendix is not a declared result",async()=>{
  for (const explicit of [false,true]) {
    const f=fixture();
    delete f.job.properties.result;
    delete f.job.properties.version;
    f.job.properties.reviewer=relation(4);
    f.job.content.at(-1).markdown=explicit?"Приложение":"Условия поставщика · v7";
    const {result,...short}=request;
    const reply=await f.run(explicit?request:short);
    assert.equal(reply.kind,"changed");
    assert.equal(f.patches.length+f.sent.length,0);
  }
});

test("a transport disconnect without a refusal causes a fresh attempt, without touching published fields",async()=>{
  const f=fixture();
  f.replies=[{kind:"disconnected"}];
  f.io.outcome=async()=>({kind:"accepted"});
  assert.equal((await f.run()).kind,"submitted");
  assert.equal(f.patches.length,0);
  assert.equal(f.sent.length,2);
  assert.deepEqual(f.waits,[5]);
});

test("only a confirmed launch of this exact request can be reused",async()=>{
  for(const change of ["none","revision","text","recipient","version","question"]) {
    const f=fixture(),run=makeReview(f.io,scope);
    const input={...request};
    f.io.outcome=async()=>({kind:"accepted"});
    assert.equal((await run(input,"submit")).kind,"submitted");
    f.statuses=[{kind:"recorded",snapshot}];
    if(change==="revision")f.job.metadata.lastModifiedAt="2026-12-31T17:00:00Z";
    if(change==="text")f.job.content.at(-1).content[0].markdown="Изменённый расчёт";
    if(change==="recipient")f.people[1].content=person(33,"Другой адрес").content;
    if(change==="version")f.job.properties.version="Стоимость · v2";
    if(change==="question")input.question=f.job.properties.next="Какие риски остались?";
    const receipt=await run(input,"submit");
    assert.equal(receipt.kind,change==="none"?"recorded":"submitted",change);
    assert.equal(f.sent.length,change==="none"?1:2,change);
    assert.equal(f.patches.length,0);
  }
});
test("the final check also sees changes within a single timestamp",async()=>{
  const f=fixture(),read=f.io.read;
  let changed=false;
  f.io.read=async qs=>{
    const before=await read(qs);
    if(!changed){f.job.properties.reviewer=relation(8);changed=true;}
    return before;
  };
  assert.equal((await f.run()).kind,"changed");
  assert.deepEqual([f.patches.length,f.sent.length],[0,0]);
});

test("a return to a prior reviewer retires the intermediate route before sending",async()=>{
  const recorded={kind:"recorded",snapshot};
  for(const result of ["recorded","changed","denied","paused","retired","busy"]) {
    const f=fixture();

    f.io.outcome=async()=>({kind:"accepted"});
    f.statuses=[recorded,recorded,recorded];
    let observed=0;
    f.io.observe=async r=>{
      assert.equal(r.repeat,false);
      assert.equal(r.snapshot,snapshot);
      assert.equal(r.question,undefined);
      assert.equal(r.revision,stamp);
      assert.equal(f.sent.length,0);
      observed++;
      if(result==="changed") f.job.properties.reviewer=relation(8);
      if(result==="retired") f.statuses.push(recorded);
      if(result==="busy" && observed===1) {
        f.statuses.push(recorded,recorded);
        return {kind:"busy"};
      }
      return {kind:["denied","paused"].includes(result)?result:"recorded"};
    };
    const reply=await f.run();
    const success=["recorded","busy"].includes(result);
    assert.equal(observed,result==="busy"?2:1,result);
    assert.equal(reply.kind==="submitted",success,result);
    assert.equal(f.sent.length,Number(success));
    if(success)assert.equal(f.sent[0].repeat,true);
    assert.equal(f.patches.length,0);
  }
});

test("a stale or unconfirmed return must not change the messenger's assignment",async()=>{
  for(const cause of ["withdrawn","missing","refused","failed"]) {
    const f=fixture();
    const mark={kind:"recorded",snapshot};
    f.statuses=[mark,mark,cause==="missing"?{kind:"recorded"}:mark];
    f.onStatus=()=>{
      if(cause==="withdrawn"&&f.status.length===3) f.job.properties.review=link(8,"Уже есть");
    };
    f.io.outcome=async()=>({kind:cause==="refused"?"denied":"accepted"});
    if(cause==="failed")f.io.observe=async()=>{throw Error("auto review denied");};
    if(cause==="failed")await assert.rejects(()=>f.run(),/auto review denied/);
    else assert.notEqual((await f.run()).kind,"submitted");
    assert.equal(f.sent.length,0);
  }
});

// Two independent publications are multiplexed through the same module.
test("interleaved confirmed requests A B A keep both receipts",async()=>{
  const a=fixture(),b=fixture();

  b.job.id=id(55);
  b.job.content.at(-1).id=id(66);
  b.job.properties.result=link(66,version);
  b.people[1].properties.reviews=relation(55,b.job.title);
  let peer=a;
  const io={};
  for (const key of ["read","write","observe","status","delay","outcome"])
    io[key]=(...args)=>peer.io[key](...args);
  const run=makeReview(io,scope);
  assert.equal((await run(request,"submit")).kind,"submitted");
  peer=b;
  assert.equal((await run({...request,task:id(55),result:id(66)},"submit")).kind,"submitted");
  peer=a;
  a.statuses=[{kind:"recorded",snapshot}];
  assert.equal((await run(request,"submit")).kind,"recorded");
  assert.equal(a.sent.length,1);assert.equal(b.sent.length,1);
});

test("transport cannot overwrite a concurrent question or promote a work in progress",async()=>{
  const f=fixture();
  f.job.properties.status="В работе";
  f.io.save=async()=>{throw Error("must never mutate Craft")};
  assert.notEqual((await f.run()).kind,"submitted");
  assert.equal(f.sent.length,0);
  const g=fixture();
  g.onStatus=()=>{g.job.properties.next="Другой вопрос";g.job.properties.reviewer=relation(8)};
  assert.notEqual((await g.run()).kind,"submitted");
  assert.equal(g.sent.length,0);
  assert.equal(g.job.properties.next,"Другой вопрос");
});

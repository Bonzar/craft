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
    properties:{status:"В работе", owner:relation(3), assignee:relation(3), priority:"Обычный",
      next:"Рассчитать", started:"2026-12-29"},
    metadata: {lastModifiedAt:"2026-12-29T18:53:11Z"},
    content: [{id:id(9), type:"text", markdown:"Основание"}, {id:id(6), type:"page", markdown:version,
      content:[{id:id(7), type:"text", markdown:"Ответ — 12 часов."}]}]};
  const people = [person(3, "Автор"), person(4, "Проверяющий"), person(8, "Заказчик")];
  const staff = {id:scope.staff,type:"collection",items:people};
  const log = [];
  const f = {job,staff,people,log,patches:[],status:[],sent:[],waits:[]};
  f.save = () => {
    Object.assign(job.properties, {status:"На проверке", version, result:link(6,version),
      reviewer:relation(4), next:request.question});
    job.metadata.lastModifiedAt=stamp;
    people[1].properties.reviews=relation(5,job.title);
  };
  const io = f.io = {
    async read(queries) {
      log.push(queries.map(q=>q.id));
      const row = {...job};
      delete row.content;
      const board = {type:"collection",id:scope.board,items:[row]};
      f.onRead?.(log.length,board);
      return structuredClone(queries.map(q=>[staff,job,board,...people].find(x=>x.id===q.id)));
    },
    async save(update) {
      f.patches.push(update);
      if (!f.skip) f.save();
      f.afterSave?.();
      return f.saved ?? "ok";
    },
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

test("one assignment update, verified reverse link and a single handover", async()=>{
  const f=fixture();
  const reply=await f.run();
  assert.equal(reply.kind,"submitted");
  assert.equal(f.patches.length,1);
  assert.deepEqual(f.patches[0],{board:id(1),task:id(5),reviewer:id(4),version,
    result:{blockId:id(6),title:version},next:request.question});
  assert.equal(f.sent.length,1);
  assert.deepEqual(f.sent[0], {target:id(24),sender:id(23),owner:id(23),card:id(5),source:id(6),
    revision:stamp,snapshot,question:request.question,repeat:false});
  assert.equal(f.log.length,3);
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
    f=>f.job.properties.version="Старая версия",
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

test("an update whose reply was lost is verified without repeating the write",async()=>{
  for (const saved of [true,false]) {
    const f=fixture();
    f.skip=!saved; f.saved="unknown";
    const r=await f.run();
    assert.equal(f.patches.length,1);
    assert.equal(f.sent.length,Number(saved));
    assert.equal(r.kind==="submitted",saved);
  }
});
test("do not send if any saved field, link or other content fails verification",async()=>{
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
    const f=fixture();f.afterSave=()=>change(f);await f.run();
    assert.equal(f.patches.length,1);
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
  assert.equal(f.patches.length,1);
  assert.deepEqual(f.waits,[5,10]);
  assert.deepEqual(f.sent.map(p=>p.repeat),[false,true,true]);
  assert.deepEqual(f.sent[1],{...f.sent[0],repeat:true});
  const g=fixture();g.save();g.replies=[{kind:"uncertain"}];
  g.onDelay=()=>g.job.properties.review=link(7,"Ответ");
  assert.notEqual((await g.run()).kind,"submitted");
  assert.equal(g.patches.length,0);
  assert.equal(g.sent.length,1);
});
test("no attempt after denial, a pause, malformed signal or missing snapshot",async()=>{
  for(const status of [{kind:"denied"},{kind:"paused"},{kind:"unavailable"},{kind:"ready"},
    {kind:"ready",snapshot:"not a snapshot"},{kind:"unexpected"}]) {
    const f=fixture();f.save();f.statuses=[status];await f.run();
    assert.deepEqual([f.patches.length,f.sent.length,f.waits.length],[0,0,0]);
  }
});

test("check the saved fields cheaply, allowing for a delayed reverse relation",async()=>{
  const f=fixture();
  const depths=[];
  const read=f.io.read;
  f.io.read=async qs=>{
    depths.push(qs.map(q=>q.depth));
    const answer=await read(qs);
    for (let i=0;i<qs.length;i++)if(qs[i].depth===0)delete answer[i].content;
    return answer;
  };
  f.afterSave=()=>delete f.people[1].properties.reviews;
  f.onDelay=()=>f.people[1].properties.reviews=relation(5);
  const report=await f.run();
  assert.equal(report.kind,"submitted");
  assert.deepEqual(f.waits,[2]);
  assert.deepEqual(depths,[[-1,2,1],[0,0],[0,0],[-1,2,1]]);
  assert.equal(f.patches.length,1);
  assert.equal(f.sent.length,1);
});
test("a delayed reverse link alone cannot authorize a different approval",async()=>{
  const f=fixture();
  f.afterSave=()=>delete f.people[1].properties.reviews;
  f.onDelay=()=>{
    f.people[1].properties.reviews=relation(5);
    f.job.properties.owner=relation(8);
  };
  assert.notEqual((await f.run()).kind,"submitted");
  assert.equal(f.patches.length,1);
  assert.equal(f.sent.length,0);
});
test("only the exact result can be resumed and the first committed review wins",async()=>{
  for(const op of ["denied","paused","cancelled","unavailable"]) {
    const f=fixture(); f.saved=op;
    const report=await f.run();
    assert.equal(report.kind,"stopped");assert.equal(f.sent.length,0);
  }
  for (const fact of ["accepted","started","denied","unknown","uncertain"]) {
    const f=fixture(); f.save();
    f.statuses=[{kind:"recorded",snapshot}];
    f.io.outcome=async()=>({kind:fact});
    const answer=await f.run();
    const repeated=["unknown","uncertain","started"].includes(fact);
    assert.equal(answer.kind,repeated?"submitted":fact==="denied"?"stopped":"recorded");
    assert.equal(f.patches.length,0);
    assert.equal(f.sent.length,Number(repeated));
    if(repeated)assert.equal(f.sent[0].repeat,true);
  }
});
test("no message if an answer has arrived or conditions have changed",async()=>{
  const f=fixture();f.save();f.job.properties.next="Проверить другое.";
  assert.equal((await f.run()).kind,"changed");assert.equal(f.status.length,0);
  const g=fixture();g.save();g.job.content.push({id:id(47),type:"text",markdown:"Принято"});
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
    assert.equal(f.patches.length,1);
    assert.deepEqual(f.status.map(r=>r.repeat),[false,false]);
  }
  const g=fixture();
  g.replies=[{kind:"unavailable"}];
  g.onDelay=()=>g.job.properties.review=link(7,"Ответ");
  assert.equal((await g.run()).kind,"changed");
  assert.equal(g.sent.length,1);
});

test("delivery proof during a delay stops a repeat, an old reservation does not",async()=>{
  for(const signal of ["accepted","started","denied","unknown","uncertain","ready","not_sent"]){
    const f=fixture();
    f.replies=[{kind:"uncertain"}];
    f.io.outcome=async r=>{
      assert.equal(r.source,request.result);
      return {kind:signal};
    };
    const report=await f.run();
    const done=["accepted","denied"].includes(signal);
    assert.equal(f.sent.length,done?1:2,signal);
    assert.equal(report.kind,signal==="denied"?"stopped":done?"recorded":"submitted");
    assert.equal(f.patches.length,1);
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
    if (i>3)board.items.push({id:id(101),type:"collectionItem",properties:{
      owner:relation(4),assignee:relation(4),reviewer:relation(3),
      status:"На проверке",result:link(63,"Отчёт")}});
  };
  const reply=await g.run();
  assert.deepEqual(reply,{kind:"pending",detail:id(101)});
  assert.equal(g.sent.length,1);
  assert.equal(g.patches.length,1);
});

test("task, colleague and question suffice when the result is unambiguous",async()=>{
  const {result,...short}=request;
  for(const already of [true,false]) {
    const f=fixture();
    if(already)f.save();
    const answer=await f.run(short);
    assert.equal(answer.kind,"submitted");
    assert.equal(f.sent[0].source,result);
    assert.equal(f.patches.length,Number(!already));
  }
  const g=fixture();
  g.job.content.unshift({...g.job.content[1],id:id(11),markdown:"Иной расчёт"});
  assert.equal((await g.run(short)).kind,"changed");
  assert.equal(g.patches.length,0);
  assert.equal((await g.run()).kind,"submitted");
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
    f.afterSave=()=>Object.assign(f.job.properties,{result:link(6,title),version});
    const result=await f.run();
    assert.equal(result.kind,"submitted");
    assert.equal(f.patches[0].version,version);
    assert.deepEqual(f.patches[0].result,{blockId:id(6),title});
    assert.equal(f.sent.length,1);
  }
  const g=fixture();g.save();
  g.onStatus=()=>g.job.properties.version="Иная";
  assert.notEqual((await g.run()).kind,"submitted");
  assert.equal(g.sent.length,0);
  const h=fixture();h.job.content.at(-1).markdown="Обсуждение, версия не выбрана";
  const {result,...without}=request;
  assert.equal((await h.run(without)).kind,"changed");
  assert.equal(h.patches.length,0);
});

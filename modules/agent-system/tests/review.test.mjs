import {strict as assert} from "node:assert";
import {readFileSync} from "node:fs";
import {test} from "node:test";

const makeReview = Function("return " + readFileSync(new URL("../lib/review.js", import.meta.url), "utf8"))();
const id = n => "00000000-0000-0000-0000-" + n.toString(16).padStart(12, "0");
const relation = (n, title = "Старое имя") => ({relations: [{blockId: id(n), title}]});
const link = (n, title) => ({title, reference: {blockId: id(n)}});
const stamp = "2026-12-30T19:34:05.000+03:00";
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
    async write(route,previous,verify) {
      f.status.push({route,previous});
      f.onStatus?.();
      if (!await verify()) return {kind:"changed"};
      f.sent.push(route);
      return f.replies?.shift() ?? {kind:"accepted"};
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
    revision:stamp,version,author:"Автор",question:request.question});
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
  const f=fixture();f.replies=[{kind:"unknown"},{kind:"unknown"},{kind:"accepted"}];
  assert.equal((await f.run()).kind,"submitted");
  assert.equal(f.patches.length,0);
  assert.deepEqual(f.waits,[5,10]);
  assert.deepEqual(f.sent,[f.sent[0],f.sent[0],f.sent[0]]);
  assert.deepEqual(f.status.map(x=>x.previous?.kind),[undefined,"unknown","unknown"]);
  const g=fixture();g.replies=[{kind:"unknown"}];
  g.onDelay=()=>g.job.properties.review=link(7,"Ответ");
  assert.notEqual((await g.run()).kind,"submitted");
  assert.equal(g.patches.length,0);
  assert.equal(g.sent.length,1);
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

test("a busy destination is retried with a capped delay, except for a real reciprocal request",async()=>{
  const f=fixture();
  f.replies=Array.from({length:6},()=>({kind:"busy"}));
  assert.equal((await f.run()).kind,"submitted");
  assert.deepEqual(f.waits,[5,10,20,40,60,60]);
  assert.equal(f.sent.length,7);
  const g=fixture();
  g.replies=[{kind:"busy"}];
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

test("a denied or incompatible command cannot choose a fallback transport",async()=>{
  for(const kind of ["denied","wrong-target","unsupported","invalid","stopped","success","paused"]){
    const f=fixture();
    f.replies=[{kind}];
    assert.equal((await f.run()).kind,"stopped");
    assert.deepEqual(f.waits,[]);
    assert.equal(f.sent.length,1);
  }
});
test("a retry needs measured evidence for this invocation only",async()=>{
  const f=fixture();
  f.io.delay=async delay=>delay*1000+4;
  f.replies=[{kind:"busy"},{kind:"disconnected"},{kind:"unknown"},{kind:"accepted",session:42}];
  assert.deepEqual(await f.run(),{kind:"submitted",session:42});
  assert.deepEqual(f.status.map(i=>i.previous),[undefined,
    {kind:"busy",required:5,elapsed:5004},
    {kind:"disconnected",required:10,elapsed:10004},
    {kind:"unknown",required:20,elapsed:20004}]);
  const next=fixture();
  next.io.delay=async()=>4800;
  next.replies=[{kind:"busy"}];
  assert.equal((await next.run()).kind,"unconfirmed");
  assert.equal(next.sent.length,1);
});
test("a busy thread yields only to real reciprocal work and cannot authorize a new recipient",async()=>{
  const f=fixture();
  f.replies=[{kind:"busy"}];
  f.onDelay=()=>{f.people[1].content=person(8,"Замена").content;};
  assert.equal((await f.run()).kind,"changed");
  assert.equal(f.sent.length,1);
  assert.equal(f.status.length,1);
});
test("the recipient's signed review stops the next attempt after a disconnect",async()=>{
  const f=fixture();
  f.replies=[{kind:"disconnected"}];
  f.onDelay=()=>{f.job.content.push({type:"text",id:id(137),markdown:"Результат проверки"});};
  assert.equal((await f.run()).kind,"changed");
  assert.equal(f.sent.length,1);
});
test("a retry is never suppressed by a prior in-memory receipt",async()=>{
  const f=fixture(),run=makeReview(f.io,scope);
  assert.equal((await run(request,"submit")).kind,"submitted");
  assert.equal((await run(request,"submit")).kind,"submitted");
  assert.equal(f.sent.length,2);
  assert.equal(f.patches.length,0);
});

test("the sender label always comes from the published assignee",async()=>{
  const f=fixture();
  assert.equal((await f.run({...request,author:"Чужая подпись"})).kind,"submitted");
  assert.equal(f.sent[0].author,"Автор");
  const g=fixture();
  g.people[0].title="Подпись\nПодмена";
  assert.notEqual((await g.run()).kind,"submitted");
  assert.equal(g.sent.length,0);
  const k=fixture();
  k.onStatus=()=>k.people[0].title="Другой отправитель";
  assert.equal((await k.run()).kind,"changed");
  assert.equal(k.sent.length,0);
});
test("two employee cards cannot share one address even with different case",async()=>{
  const f=fixture();
  const thread="abcd0000-0000-0000-0000-000000000012";
  f.people[1].content[0].markdown="[Написать в рабочий чат](https://chatgpt.com/local/"+thread+")";
  f.people[2].content[0].markdown="[Написать в рабочий чат](https://chatgpt.com/local/"+thread.toUpperCase()+")";
  assert.notEqual((await f.run()).kind,"submitted");
  assert.equal(f.sent.length,0);
});

test("the published task goes through the local terminal only, with a new check on each attempt",async()=>{
  const bridge=Function("return "+readFileSync(new URL("../lib/review-tools.js",import.meta.url),"utf8"))();
  for (const variant of ["ok","busy","disconnect","refusal","interrupted","reassigned","added-review","throttled","lost-new-version"]) {
    const f=fixture(),prompts=[],commands=[],order=[];
    const port=bridge({
      async exec_command(opts) {
        commands.push(opts);
        if (variant==="reassigned") f.job.properties.reviewer=relation(8);
        if (variant==="interrupted") f.io.read=async()=>{throw Error("read stopped")};
        return {output:"Сообщение в рабочий чат: ",session_id:17};
      },
      async write_stdin({chars}) {
        if(chars==="\u0003") {order.push("cancel");return {output:"",exit_code:130};}
        if (chars==="") throw Error("session not found");
        prompts.push(JSON.parse(chars));
        if(prompts.length===1) {
          if(variant==="throttled" || variant==="lost-new-version") throw Error("429 Too Many Requests. Retry-After: 35");
          if(variant==="busy") return {exit_code:1,output:"busy\n"};
          if(variant==="disconnect" || variant==="added-review") return {exit_code:1,output:"disconnected\n"};
          if(variant==="refusal") return {exit_code:1,output:"denied\n"};
        }
        return {session_id:17,output:"accepted\n"};
      },
    },{repo:"/test/craft",profile:["/example/client.conf","example-host","/example/bin/codex"],space:id(90)});
    f.io.write=port.write;
    f.io.delay=async n=>{
      if (variant==="added-review") f.job.properties.review=link(7,"Готово");
      if (variant==="throttled" || variant==="lost-new-version") assert.equal(n,35);
      if (variant==="lost-new-version") f.job.properties.version="Two";
      return n*1000+8;
    };
    if(variant==="interrupted") {
      await assert.rejects(f.run,/read stopped/);
      assert.deepEqual(order,["cancel"]);assert.equal(prompts.length,0);
      continue;
    }
    const r=await f.run();
    assert.equal(f.patches.length,0);
    if(variant==="reassigned") {
      assert.deepEqual(order,["cancel"]);
      assert.equal(prompts.length,0);assert.equal(r.kind,"changed");continue;
    }
    const retry=["busy","disconnect","throttled"].includes(variant);
    assert.equal(prompts.length,retry?2:1);
    assert.equal(commands.length,prompts.length);
    assert.deepEqual(prompts[0],{thread:id(24),card:id(5),source:id(6),space:id(90),
      text:"Автор · "+request.question});
    if(retry) {
      assert.deepEqual(prompts[1],prompts[0]);
      assert.match(commands[1].justification,variant==="throttled"?/35008 мс.*35 с/:/5008 мс/);
    }
    if(variant==="added-review" || variant==="lost-new-version") assert.equal(r.kind,"changed");
    else if(variant==="refusal") assert.equal(r.kind,"stopped");
    else assert.deepEqual(r,{kind:"submitted",session:17});
  }
});

test("a published result can be first when earlier entries demonstrably predate it",async()=>{
  const build=()=>{
    const f=fixture();
    const [older,current]=f.job.content;
    const early="2026-12-30T16:00:00Z",later="2026-12-30T16:35:01Z";
    older.metadata={createdAt:early,lastModifiedAt:early};
    current.metadata={createdAt:stamp,lastModifiedAt:later};
    f.job.content.reverse();
    return f;
  };
  const f=build();
  assert.equal((await f.run()).kind,"submitted");
  for(const update of [
    historic=>delete historic.metadata,
    historic=>historic.metadata.lastModifiedAt=stamp,
    historic=>historic.metadata.lastModifiedAt="2026-12-30T16:35:10Z",
    historic=>historic.metadata.lastModifiedAt="not a date",
    (historic,result)=>delete result.metadata.createdAt
  ]) {
    const g=build();
    update(g.job.content[1],g.job.content[0]);
    assert.equal((await g.run()).kind,"changed");
    assert.equal(g.sent.length,0);
  }
});

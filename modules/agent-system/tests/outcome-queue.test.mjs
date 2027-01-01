import {test} from "node:test";
import {strict as assert} from "node:assert";
import {readFileSync} from "node:fs";

const load=name=>Function("return "+readFileSync(new URL("../lib/"+name+".js",import.meta.url),"utf8"))();
const queue=load("outcome-queue"),reviewTools=load("review-tools");
const id=n=>"00000000-0000-0000-0000-"+String(n).padStart(12,"0");
const config={board:id(1),projects:id(2),inbox:id(3),staff:id(4),customer:"Тест",from:"Теста"};
const staff=n=>({type:"collectionItem",id:id(n),title:"Peer"+n,
  properties:{state:"Работает",availability:"Принимает задачи"},
  content:[text(n+90,"[Написать в рабочий чат](https://chatgpt.com/local/"+id(n+20)+")")]});
const text=(n,markdown)=>({id:id(n),type:"text",markdown});
const collection=(n,...items)=>({type:"collection",id:id(n),items});
const rel=n=>({relations:[{blockId:id(n)}]});
const link=n=>({reference:{blockId:id(n)}});
const version="План на день · v7";
const item=(n,properties,...content)=>({type:"collectionItem",id:id(n),properties,title:"Record "+n,content});
function fixture() {
  const request=text(10,"**Пожелание · команде от Теста · 11:42.** Не присылай сырые данные.");
  const answer=item(9,{from:"Директор",answer:"Итог готов",work:link(6)});
  const project=item(6,{status:"Ждём",source:link(9),tasks:rel(5)},request);
  const result={type:"page",id:id(11),markdown:version,content:[text(12,"Внутренний материал")]};
  const job=item(5,{source:link(10),owner:rel(20),assignee:rel(21),result:link(11),
    status:"Закрыта",closed:"2027-01-01",project:rel(6),version,next:"Показ и выпуск отложены."},result);
  return {job,project,request,answer,result,docs:[collection(1,job),collection(2,project),collection(3,answer),
    collection(4,staff(20),staff(21))]};
}
function client(s,{response="accepted",onPrompt}={}) {
  const sent=[];
  const io=reviewTools({
    mcp__codex_apps__craft_craft_read:async({command})=>({content:command.split("; ").map(cmd=>{
      const part=cmd.split(" ");
      // A detached card may still be readable by a direct link.
      const b=[...s.docs.flatMap(p=>[p,...p.items]),s.job].find(p=>p.id===part[2]);
      assert.ok(b);
      const data=structuredClone(b);
      if(data.type==="collection"&&part[4]==="1")for(const t of data.items)delete t.content;
      return {type:"text",text:JSON.stringify({data:[data]})};
    })}),
    exec_command:async()=>{if(onPrompt)onPrompt();return {session_id:1,output:"Сообщение в рабочий чат: "}},
    write_stdin:async({chars})=>{
      if(chars==="\x03")return {output:"",exit_code:1};
      sent.push(JSON.parse(chars));return {output:response+"\n",exit_code:response==="accepted"?0:1};
    }
  },{space:id(40),repo:"/test/craft",profile:["/demo/cfg","demo","/demo/bin/codex"],
    delay:async()=>assert.fail("the next independent pass handles retries")});
  return {pending:queue(io,config),sent,io};
}
// A trusted operator checks scope, origin and delivery. A title, a mention,
// a written answer or a link to a result cannot substitute for this check.
const approve=({request,material})=>({open:true,request:request.id,material});
test("a later direct request survives a director's answered case and a paused project",async()=>{
  const s=fixture(),{pending,sent}=client(s);
  const [a]=await pending();
  assert.equal(a.card,s.job.id);assert.equal(a.employee,id(20));assert.equal(a.request,s.request.id);
  assert.equal(a.material,s.result.id);
  assert.equal((await a.attempt(approve)).kind,"preview");assert.equal(sent.length,0);
  assert.equal((await a.attempt(approve,"attempt")).kind,"submitted");
  assert.equal(sent.length,1);assert.equal(sent[0].thread,id(40));
  assert.equal(sent[0].card,s.job.id);assert.equal(sent[0].source,s.result.id);
  assert.doesNotMatch(sent[0].text,/сырые|v7|План на день|Теста|Внутренний материал/);
});
test("punctuation and a leading Craft date preserve the same later request",async()=>{
  for(const status of ["Закрыта","Отменена","Ждём"])for(const inInbox of [true,false]){
    const s=fixture();s.job.properties.status=status;
    if(inInbox){s.project.content=[];s.answer.content.push(s.request)}
    const c=client(s);
    for(const label of ["**Пожелание от Теста**","**Пожелание от Теста.** Данные",
        "[1 января](date://2027-01-01) · **Тест через Дота** · Данные",
        "[Сегодня](date://2027-01-01) Тест через Дота. Данные",
        "**[1 января](date://2027-01-01) — Тест через Дота.**",
        "**Пожелание от\u00a0Теста!**","Инвестор…"]){
      s.request.markdown=label;
      const entries=await c.pending();assert.equal(entries.length,1,label);
      const [a]=entries;assert.equal(a.kind,"outcome",label);assert.equal(a.request,s.request.id);
      assert.equal((await a.attempt(approve)).kind,"preview");
    }
    assert.equal(c.sent.length,0);
  }
});
test("emphasis of the date, author, or whole line never changes the source identity",async()=>{
  for(const status of ["Закрыта","Отменена","Ждём"])for(const inInbox of [true,false]){
    const s=fixture(),c=client(s);s.job.properties.status=status;
    if(inInbox){s.project.content=[];s.answer.content.push(s.request)}
    const day="[2 января](date://2027-01-02)",name="Тест через Дота";
    const styles=[day,"**"+day+"**","[**2 января**](date://2027-01-02)"];
    for(const prefix of styles)for(const author of [name,"**"+name+"**","**Тест** через Дота"]){
      const line=prefix+" · "+author+" · Пришлите итог.";
      for(const heading of [line,"**"+line+"**"]){
        s.request.markdown=heading;
        const entries=await c.pending();assert.equal(entries.length,1,heading);
        const [a]=entries;assert.equal(a.kind,"outcome",heading);
        assert.equal(a.request,s.request.id);assert.equal(a.card,s.job.id);
        assert.equal((await a.attempt(approve)).kind,"preview");
      }
    }
    assert.equal(c.sent.length,0);
  }
});
test("uncertain attribution only allows inspection and dates cannot turn quotes into requests",async()=>{
  const s=fixture(),c=client(s);
  for(const label of ["[Дата](date://wrong) · Тест через Дота","Пожелание от Теста/коллеги",
      "**[Дата](date://wrong)** · Тест через Дота","**Письмо сотрудника** · Тест через Дота",
      "[Сегодня](https://example.test/) · Тест через Дота","**Пожелание от Теста.тест**"]){
    s.request.markdown=label;
    const entries=await c.pending();assert.equal(entries.length,1,label);
    assert.equal(entries[0].kind,"check",label);assert.equal(entries[0].request,s.request.id);
    assert.equal(entries[0].attempt,undefined);
  }
  for(const label of ["> Тест через Дота","~Тест через Дота~","«Тест через Дота»","Тестирование"]){
    s.request.markdown="[Дата](date://2027-01-01) · "+label;
    assert.deepEqual(await c.pending(),[]);
  }
  assert.equal(c.sent.length,0);
});
test("an ambiguous or changed source cannot trigger an owner message",async()=>{
  for(const style of [{listStyle:"bullet"},{indentationLevel:1}]){
    const s=fixture(),c=client(s);
    s.request.markdown="**[Сегодня](date://2027-01-02)** · Тест через Дота";
    const [before]=await c.pending();Object.assign(s.request,style);
    const [after]=await c.pending();
    assert.equal(after.request,before.request);assert.equal(after.kind,"check");
    assert.equal(after.attempt,undefined);
    assert.equal((await before.attempt(approve,"attempt")).kind,"changed");
    assert.equal(c.sent.length,0);
  }
});
test("a populated answer is not proof of delivery and a proven handoff stops the next pass",async()=>{
  const s=fixture();s.job.properties.source=link(9);s.answer.properties.from="Пользователь";
  s.answer.properties.work=link(5);
  const first=client(s,{response:"busy"});
  const [a]=await first.pending();
  assert.deepEqual(await a.attempt(approve,"attempt"),{kind:"retry",detail:"busy",retryAfter:5});
  const resumed=client(s);
  const [b]=await resumed.pending();await b.attempt(approve,"attempt");
  assert.equal(resumed.sent.length,1);
  s.job.content.push(text(17,"Delivered"));
  const next=client(s);const [c]=await next.pending();
  assert.equal((await c.attempt(ctx=>ctx.job.content.some(x=>x.id===id(17))?false:approve(ctx),"attempt")).kind,"changed");
  assert.equal(next.sent.length,0);
});
test("a pause or cancellation merits a check even without a result or release",async()=>{
  for(const status of ["Ждём","Отменена","Закрыта"]){
    const s=fixture();s.job.properties.status=status;
    delete s.job.properties.result;delete s.job.properties.version;
    const c=client(s);const [a]=await c.pending();assert.equal(a.material,s.job.id);
    await a.attempt(approve,"attempt");assert.equal(c.sent[0].source,s.job.id);
  }
});
test("unrelated cases, staff notes, quotes and superseded plans do not become customer requests",async()=>{
  for(const line of ["Сотрудник передал Тесту результат","Пример от коллеги","Ответ на вопрос руководителя об опыте Теста",
      "> Тест через Дота · Команде","Просьба о расчёте\nТест через Дота · Данные","Данные от Теста2","Заказ от Тестами"]){
    const s=fixture();s.request.markdown=line;
    assert.equal((await client(s).pending()).length,0,line);
  }
  for(const status of ["В плане","В работе","Назначена","На проверке","На решении"]) {
    const s=fixture();s.job.properties.status=status;assert.deepEqual(await client(s).pending(),[]);
  }
});
test("no transfer on stale or ambiguous authorization",async()=>{
  const s=fixture(),c=client(s);const [a]=await c.pending();
  for(const decision of [true,false,undefined,{open:true},{open:true,request:id(10),material:id(19)}]) {
    assert.equal((await a.attempt(()=>decision,"attempt")).kind,"changed");
  }
  await assert.rejects(a.attempt(approve,"submit"));
  assert.equal(c.sent.length,0);
});
test("the source, owner, project, result and its status are rechecked at the terminal",async()=>{
  for(const change of [
    s=>s.job.properties.owner=rel(21),
    s=>s.job.properties.status="В работе",
    s=>s.job.properties.next="Уже решено",
    s=>s.job.properties.version="v8",
    s=>s.job.properties.result=link(13),
    s=>s.request.markdown+=" изменено",
    s=>s.project.properties.status="Отменён",
    s=>s.project.content=[],
    s=>s.docs[0].items=[],
    s=>s.job.content.push(text(16,"Подтверждена отправка")),
    s=>s.docs[3].items[0].properties.state="Уволен"
  ]){
    const s=fixture(),c=client(s,{onPrompt:()=>change(s)});
    const [a]=await c.pending();
    assert.equal((await a.attempt(approve,"attempt")).kind,"changed",String(change));
    assert.deepEqual(c.sent,[]);
  }
});
test("missing owner or detached source cannot be routed by name",async()=>{
  for(const change of [s=>delete s.job.properties.owner,s=>s.job.properties.owner.relations.push({blockId:id(21)}),
      s=>s.job.properties.project=rel(55),s=>s.job.properties.source=link(18),s=>s.job.properties.result=link(18)]) {
    const s=fixture();change(s);
    const c=client(s);
    for(const a of await c.pending())if(a.attempt)await a.attempt(approve,"attempt");
    assert.equal(c.sent.length,0);
  }
});
test("a later question may live inside a director's case",async()=>{
  const s=fixture();
  s.project.content=[];s.answer.content.push(s.request);
  const c=client(s),[a]=await c.pending();
  assert.equal(a.request,s.request.id);await a.attempt(approve,"attempt");
  assert.equal(c.sent.length,1);
});
test("check each reference to the original request, including a failed handoff",async()=>{
  const s=fixture();
  s.job.content.push(text(17,"Не дошло [по просьбе](block://"+s.request.id+")"),
    text(18,"Предыдущий ответ [по просьбе](block://"+s.request.id+")"));
  const c=client(s),[a]=await c.pending();
  for(const checked of [[],[id(17)],[id(17),id(17)],[id(18),id(15)]]) {
    assert.equal((await a.attempt(ctx=>({...approve(ctx),checked}),"attempt")).kind,"changed");
  }
  assert.equal(c.sent.length,0);
  assert.equal((await a.attempt(ctx=>({...approve(ctx),checked:ctx.references}),"attempt")).kind,"submitted");
  assert.equal(c.sent.length,1);
});
test("an explicit refusal is terminal and neither missing permissions nor replies get retried here",async()=>{
  const s=fixture(),c=client(s,{response:"denied"}),[a]=await c.pending();
  assert.deepEqual(await a.attempt(approve,"attempt"),{kind:"stopped",detail:"denied"});
  assert.equal(c.sent.length,1);
  s.docs[3].items[0].properties.availability="По согласованию";
  const fresh=client(s);const [b]=await fresh.pending();
  assert.equal((await b.attempt(approve,"attempt")).kind,"changed");
  assert.equal(fresh.sent.length,0);
});

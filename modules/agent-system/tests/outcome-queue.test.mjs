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
      const b=[...s.docs.flatMap(p=>[p,...p.items]),s.job,s.project].find(p=>p.id===part[2]);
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

const ref=n=>"[ссылка](block://"+id(n)+")";
const inspect=c=>({...approve(c),checked:c.references});
const find=async(c,n=22)=>(await c.pending()).find(e=>e.request===id(n));
function twoRequests() {
  const s=fixture();
  s.project.properties.owner=rel(20);
  const other=text(22,"**Тест через Дота · Команде**\nКто отвечает за работу?");
  const decision=text(23,"Утвердили состав "+ref(22));
  const pending=item(24,{project:rel(6),owner:rel(21),status:"В плане",
    result:link(25),source:link(22),version:"Материал другого дела"},
    text(25,"Отложено"),decision);
  s.docs[0].items.push(pending);
  s.project.properties.tasks.relations.push({blockId:pending.id});
  s.job.content.push(text(26,"Доставлено "+ref(10)+" "+ref(11)));
  s.project.content.push(other,text(27,"Уточнить доставку "+ref(22)+" "+ref(23)));
  return {...s,other,decision,pending};
}
test("the project owner's reply survives a deferred task and an unrelated successful delivery",async()=>{
  const c=client(twoRequests()),entries=await c.pending();
  assert.equal(entries.length,2);
  const a=await find(c);
  assert.equal(a.scope,"project");assert.equal(a.employee,id(20));
  assert.equal(a.card,id(6));assert.equal(a.material,id(22));
  assert.deepEqual(new Set(a.references),new Set([id(23),id(27)]));
  assert.equal((await a.attempt(approve,"attempt")).kind,"changed");
  assert.equal((await a.attempt(inspect,"attempt")).kind,"submitted");
  assert.equal(c.sent.length,1);assert.equal(c.sent[0].source,id(22));
  assert.equal(c.sent[0].card,id(6));assert.equal(c.sent[0].thread,id(40));
  assert.doesNotMatch(c.sent[0].text,/состав|Тест|отложено|другого дела/);
});
test("a new pass recovers a lost handoff without waking the customer or changing an old plan",async()=>{
  for(const response of ["busy","disconnected","unknown","accepted"]){
    const s=twoRequests(),before=structuredClone(s.pending),first=client(s,{response});
    const result=await (await find(first)).attempt(inspect,"attempt");
    assert.equal(result.kind,response==="accepted"?"submitted":"retry");
    const second=client(s);
    assert.equal((await (await find(second)).attempt(inspect,"attempt")).kind,"submitted");
    assert.deepEqual(first.sent,second.sent);
    s.project.content.push(text(28,"Доставлено "+ref(22)+" "+ref(23)));
    const third=client(s),b=await find(third);
    assert.equal(await b.matches(id(28),id(23)),true);
    assert.equal(await b.matches(id(26),id(11)),false);
    assert.equal(await b.matches(id(28),id(25)),false);
    assert.equal((await b.attempt(()=>false,"attempt")).kind,"changed");
    assert.deepEqual(third.sent,[]);assert.deepEqual(s.pending,before);
  }
});
test("a forwarded request is still owed if the only decision sits inside deferred work",async()=>{
  for(const heading of ["**Поручение от Теста · 12:10**","**[2 января](date://2027-01-02) · Уточнение от Теста.**"])
    for(const mode of ["decision","started","neither"]){
      const s=twoRequests(),c=client(s);
      s.other.markdown=heading+" Передайте итог.";
      s.project.content=s.project.content.filter(b=>b.id!==id(27));
      if(mode!=="decision")s.pending.content=s.pending.content.filter(b=>b.id!==id(23));
      if(mode==="started")s.pending.properties.started="2027-01-01";
      const a=await find(c);
      if(mode==="neither"){assert.equal(a,undefined);continue}
      assert.equal(a.scope,"project");assert.equal(a.employee,id(20));
      assert.equal((await a.attempt(inspect)).kind,"preview");
      assert.deepEqual(c.sent,[]);
    }
});
test("a link pair is only a hint; neither a failed attempt nor an older version clears a request",async()=>{
  const s=twoRequests(),c=client(s);
  s.project.content.push(text(28,"Не дошло "+ref(10)+" "+ref(11)));
  const a=await find(c,10);
  assert.equal(await a.matches(id(28),id(11)),true);
  assert.equal((await a.attempt(inspect,"attempt")).kind,"submitted");
  s.job.properties.version="v8";
  s.job.properties.result=link(29);s.job.content.push(text(29,"Обновлено"));
  assert.equal(await a.matches(id(26),id(11)),false);
  const b=await find(c,10);
  assert.equal(await b.matches(id(26),id(11)),false);
  assert.equal(await b.matches(id(26),id(29)),false);
  assert.equal((await b.attempt(inspect)).kind,"preview");
  assert.equal(c.sent.length,1);
});
test("identical requests to a project without task cards remain independent",async()=>{
  for(const status of ["В работе","Ждём","Завершён","Остановлен"]){
    const s=twoRequests();s.docs[0].items=[];
    s.project.properties.status=status;delete s.project.properties.tasks;
    s.project.content=[s.other,text(29,s.other.markdown)];
    const c=client(s),entries=await c.pending();
    assert.deepEqual(entries.map(a=>a.request),[id(22),id(29)]);
    for(const a of entries)assert.equal((await a.attempt(inspect)).kind,"preview");
    assert.equal(c.sent.length,0);
  }
});
test("an employee's answer mentioning the customer in a sentence is not a new project request",async()=>{
  const s=fixture();
  s.project.properties.owner=rel(20);
  s.answer.content.push(text(22,"**Прежний ответ** · Проверка идёт. От Теста ничего не требуется."),
    text(24,"Увидел "+ref(22)));
  assert.equal(await find(client(s)),undefined);
});
test("the owner sees promises before closing, across every handoff, without a send capability",async()=>{
  for(const status of ["Назначена","В работе","На проверке","На решении","Ждём","Закрыта"]){
    const s=twoRequests(),c=client(s);s.job.properties.status=status;
    for(const card of [s.job.id,s.project.id]){
      const entries=await c.pending({beforeClose:card});
      const primary=entries.find(x=>x.request===s.request.id);
      assert.equal(primary.card,s.job.id);assert.equal(primary.scope,"task");
      assert.equal(typeof primary.attempt,"undefined");
      assert.equal(await primary.matches(id(26),id(11)),true);
      if(card===s.project.id)assert.equal(entries.find(x=>x.request===s.other.id).scope,"project");
      assert.ok(entries.every(e=>!e.attempt));
    }
    await assert.rejects(c.pending({beforeClose:id(99)}));
    await assert.rejects(c.pending({beforeClose:""}));
    assert.deepEqual(c.sent,[]);
  }
});
test("a later signed request survives an older internal Source on a task or in its linked case",async()=>{
  for(const origin of ["task","row","project"]) {
    const s=fixture(),c=client(s);
    s.project.properties.owner=rel(20);
    const part=text(22,"**Тест через Дота · 1 января.** Уточните вывод.");
    if(origin==="task")s.job.content.push(part);
    if(origin==="row"){s.answer.properties.work=link(5);s.answer.content.push(part)}
    if(origin==="project")s.project.content.push(text(22,"**Просьба от Теста.** Уточните вывод."));
    const a=await find(c);
    assert.equal(a.card,id(origin==="project"?6:5));
    assert.equal((await a.attempt(inspect)).kind,"preview");
    const entries=await c.pending();
    assert.equal(entries.length,2);
    for(const e of entries)await e.attempt(inspect,"attempt");
    assert.equal(c.sent.length,2);
    assert.notDeepEqual(c.sent[0],c.sent[1]);
  }
});
test("closing a child based on a director's brief exposes the parent promises without a new delivery",async()=>{
  const s=twoRequests(),c=client(s);
  const unrelated=item(50,{owner:rel(21),status:"Ждём"},text(51,"Тест через Дота · Другой вопрос"));
  s.docs[1].items.push(unrelated);
  s.docs[0].items.push(item(31,{status:"На решении",source:link(9),project:rel(6),owner:rel(20)}));
  s.project.properties.tasks.relations.push({blockId:id(31)});
  const pending=await c.pending({beforeClose:id(31)});
  assert.deepEqual(pending.map(r=>r.request),[id(10),id(22)]);
  assert.ok(pending.every(r=>!r.attempt));
  assert.deepEqual(c.sent,[]);
});
test("a matching pair predating a revised decision or request cannot confirm the revision",async()=>{
  for(const changed of ["request","result"]){
    const s=twoRequests(),c=client(s);
    s.job.content.at(-1).metadata={createdAt:"2026-03-19T13:00:00+03:00"};
    s[changed].metadata={lastModifiedAt:"2026-03-19T10:01:00Z"};
    const a=await find(c,10);
    assert.equal(await a.matches(id(26),id(11)),false);
    assert.equal((await a.attempt(inspect)).kind,"preview");
  }
});
test("an outstanding request never authorizes acting on two conflicting project owners",async()=>{
  const s=fixture(),c=client(s);
  s.answer.properties.from="Пользователь";delete s.answer.properties.work;
  s.project.properties.owner=rel(20);
  s.docs[1].items.push(item(40,{source:link(9),status:"Ждём",owner:rel(21)}));
  const entries=(await c.pending()).filter(e=>e.request===id(9));
  assert.ok(entries.length>0&&entries.every(e=>e.kind==="check" && !e.attempt));
});
test("a new closure takes over; an old project check cannot race a fresh delivery or edit",async()=>{
  for(const edit of [
    s=>s.project.properties.owner=rel(21),
    s=>s.project.content.push(text(28,"Передано "+ref(22)+" "+ref(23))),
    s=>s.other.markdown+=" изменено",
    s=>s.decision.markdown+=" изменено",
    s=>s.pending.properties.status="Закрыта",
    s=>s.docs[1].items=[],
    s=>s.docs[0].items.pop()
  ]){
    const s=twoRequests(),c=client(s,{onPrompt:()=>edit(s)});
    const a=await find(c);
    assert.equal((await a.attempt(inspect,"attempt")).kind,"changed",String(edit));
    assert.equal(c.sent.length,0);
  }
  const s=twoRequests();s.pending.properties.status="Закрыта";
  const entries=(await client(s).pending()).filter(e=>e.request===s.other.id);
  assert.equal(entries.length,1);assert.equal(entries[0].card,id(24));
  assert.ok(entries[0].references.includes(id(27)));
});
test("a simple answer without a task still needs delivery and follows a later project link",async()=>{
  const s=fixture(),letter=item(30,{from:"Инвестор",owner:rel(20),answer:"Решено"});
  s.docs[2].items.push(letter);
  const c=client(s),a=await find(c,30);
  assert.equal(a.scope,"inbox");assert.equal(a.card,letter.id);
  assert.equal((await a.attempt(inspect)).kind,"preview");
  letter.properties.work=link(6);s.project.properties.owner=rel(21);
  assert.equal((await a.attempt(inspect,"attempt")).kind,"changed");
  const b=await find(c,30);
  assert.equal(b.scope,"project");assert.equal(b.card,s.project.id);
  assert.equal(b.employee,id(21));
  delete letter.properties.work;delete letter.properties.answer;
  assert.equal(await find(c,30),undefined);
  letter.properties.answer="Ответ";letter.properties.from="Директор";
  assert.equal(await find(c,30),undefined);assert.equal(c.sent.length,0);
});
test("an answer or decision inside a task remains visible after a busy handoff and a status change",async()=>{
  for(const status of ["В плане","Назначена","В работе","На проверке","На решении"])
    for(const place of ["letter","follow-up","task"]){
      const s=fixture();
      s.job.properties.status="Ждём";
      s.project.content=[];s.answer.properties.work=link(5);
      if(place==="letter"){
        s.answer.properties.from="Пользователь";s.job.properties.source=link(9);
      }else{
        const parts=place==="task"?s.job.content:s.answer.content;
        parts.push(s.request,text(23,"Уточнили "+ref(10)));
      }
      const n=place==="letter"?9:10;
      const first=client(s,{response:"busy"}),old=await find(first,n);
      assert.equal((await old.attempt(inspect,"attempt")).kind,"retry");
      s.job.properties.status=status;
      assert.equal((await old.attempt(inspect,"attempt")).kind,"changed");
      const next=client(s),b=await find(next,n);
      assert.equal(b?.employee,id(20),place+" "+status);
      const [scope]=await next.pending({beforeClose:s.project.id});
      assert.equal(scope.request,b.request);assert.equal(scope.attempt,undefined);
      assert.equal((await b.attempt(inspect)).kind,"preview");
      assert.deepEqual(next.sent,[]);
    }
});
test("a future linked request without a response stays out of delivery, and edits invalidate an old answer",async()=>{
  const s=fixture();
  s.project.content=[];s.answer.properties.work=link(5);s.answer.properties.from="Инвестор";
  s.job.properties.source=link(9);s.job.properties.status="В плане";
  delete s.answer.properties.answer;
  const c=client(s);
  assert.deepEqual(await c.pending(),[]);
  s.answer.properties.answer="Перенос";
  const prior=await find(c,9);assert.equal(prior?.card,s.job.id);
  s.answer.properties.answer="Другая рекомендация";
  assert.equal((await prior.attempt(inspect,"attempt")).kind,"changed");
  const later=await find(c,9);s.answer.properties.work=link(6);
  assert.equal((await later.attempt(inspect,"attempt")).kind,"changed");
  assert.deepEqual(c.sent,[]);
});
test("the same direct citation counts at closure and after restart anywhere in the case",async()=>{
  for(const origin of ["task","project","letter"])
    for(const evidence of ["task","project","letter","project-letter","sibling","sibling-letter"])
      for(const status of ["В плане","В работе","Назначена","На проверке","На решении"]){
        const s=fixture(),proof=text(28,"Решение "+ref(10));
        s.request.markdown="Поручение от Теста · 12:10";
        s.project.content=[];s.project.properties.owner=rel(20);
        const sibling=item(24,{project:rel(6),status:"В плане"});
        const caseNote=item(25,{from:"Директор",work:link(6)});
        const linked=item(26,{from:"Директор",work:link(24)});
        s.docs[0].items.push(sibling);s.docs[2].items.push(caseNote,linked);
        s.answer.properties.work=link(5);
        const cards={task:s.job,project:s.project,letter:s.answer,sibling,
          "project-letter":caseNote,"sibling-letter":linked};
        cards[origin].content.push(s.request);
        cards[evidence].content.push(proof);
        s.job.properties.status="Ждём";
        const first=client(s,{response:"busy"}),old=await find(first,10);
        assert.deepEqual(old.references,[proof.id],evidence);
        assert.equal((await old.attempt(inspect,"attempt")).kind,"retry");
        s.job.properties.status=status;
        const fresh=client(s),entries=await fresh.pending();
        assert.equal(entries.length,1,[origin,evidence,status].join(" "));
        const [row]=entries;
        assert.equal(row.employee,id(20));assert.deepEqual(row.references,[proof.id]);
        const atClose=await fresh.pending({beforeClose:s.project.id});
        assert.equal(atClose.length,1);assert.deepEqual(atClose[0].references,row.references);
        assert.equal(atClose[0].attempt,undefined);
        assert.equal((await row.attempt(approve,"attempt")).kind,"changed");
        assert.equal((await row.attempt(inspect)).kind,"preview");
        assert.deepEqual(fresh.sent,[]);
      }
});
test("a detached or unrelated reply cannot activate a planned job or keep an old send valid",async()=>{
  const s=fixture();s.job.properties.status="В плане";s.project.content=[];
  s.job.content.push(s.request);
  const other=item(30,{from:"Директор",work:link(31),answer:"Подтверждено"},text(32,"Ответ "+ref(10)));
  s.docs[2].items.push(other);s.docs[0].items.push(item(31,{status:"В работе",owner:rel(21)}));
  const c=client(s);assert.deepEqual(await c.pending(),[]);
  other.properties.work=link(5);
  const answer=await find(c,10);assert.deepEqual(answer.references,[id(32)]);
  other.properties.work=link(31);
  assert.equal((await answer.attempt(inspect,"attempt")).kind,"changed");
  assert.deepEqual(await c.pending(),[]);assert.deepEqual(c.sent,[]);
});
test("a one-way reference to a later request survives without trusting a conflicting Work or status",async()=>{
  const s=fixture();s.project.content=[];s.answer.content.push(s.request);
  delete s.answer.properties.work;
  const c=client(s);
  for(const source of [s.request,s.answer]){
    s.job.properties.source=link(source===s.request?10:9);
    const r=await find(c,10);
    assert.equal(r?.card,s.job.id);
    s.answer.properties.work=link(999);
    assert.equal((await r.attempt(inspect,"attempt")).kind,"changed");
    assert.equal((await find(c,10))?.kind,"check");
    delete s.answer.properties.work;
  }
  s.job.properties.status="???";
  assert.equal((await find(c,10))?.attempt,undefined);
  assert.deepEqual(c.sent,[]);
});
test("an isolated clarification can have a direct answer without any project or task",async()=>{
  const s=fixture(),letter=item(31,{from:"Директор",answer:"Есть ответ",owner:rel(21)},
    text(32,"Уточнение от Теста. Каков вывод?"),text(33,"Решение "+ref(32)));
  s.docs[2].items.push(letter);
  const c=client(s),b=await find(c,32);
  assert.equal(b?.scope,"inbox");assert.equal(b.employee,id(21));
  assert.equal(b.material,id(32));assert.deepEqual(b.references,[id(33)]);
  assert.equal((await b.attempt(inspect)).kind,"preview");
  letter.properties.work=link(99);
  assert.equal((await b.attempt(inspect,"attempt")).kind,"changed");
  assert.equal((await find(c,32))?.attempt,undefined);
  assert.deepEqual(c.sent,[]);
});
test("a reply in an incoming record linked only by Source survives interruption and resumption",async()=>{
  for(const status of ["В плане","В работе","Назначена","На проверке","На решении"])
    for(const source of ["record","child","project","peer"]){
      const s=fixture();
      s.request.markdown="Поручение от Теста · 12:10";
      s.project.content=[];s.job.content.push(s.request);
      delete s.answer.properties.work;delete s.project.properties.source;
      s.answer.content.push(text(33,"Вводное письмо"),text(34,"Решение "+ref(10)));
      const sibling=item(35,{project:rel(6),status:"В плане"});
      s.docs[0].items.push(sibling);
      const row=source==="project"?s.project:source==="peer"?sibling:s.job;
      row.properties.source=link(source==="child"?33:9);
      s.job.properties.status="Ждём";
      const busy=client(s,{response:"busy"}),old=await find(busy,10);
      assert.deepEqual(old.references,[id(34)]);
      assert.equal((await old.attempt(inspect,"attempt")).kind,"retry");
      s.job.properties.status=status;
      const c=client(s),b=await find(c,10);
      assert.equal(b?.card,s.job.id);assert.deepEqual(b.references,[id(34)]);
      assert.equal((await b.attempt(inspect)).kind,"preview");
      delete row.properties.source;
      assert.equal((await b.attempt(inspect,"attempt")).kind,"changed");
      assert.equal(await find(c,10),undefined);assert.deepEqual(c.sent,[]);
    }
});
test("a conflicting reverse link cannot silently redirect evidence filed through Source",async()=>{
  const s=fixture();
  s.project.content=[];s.job.content.push(s.request);
  s.job.properties.status="В работе";s.job.properties.source=link(9);
  s.answer.content.push(text(33,"Решение "+ref(10)));
  delete s.answer.properties.work;
  const c=client(s,{onPrompt:()=>{s.answer.properties.work=link(50)}});
  const old=await find(c,10);
  assert.equal((await old.attempt(inspect,"attempt")).kind,"changed");
  const changed=await find(c,10);
  assert.equal(changed.kind,"check");assert.equal(changed.attempt,undefined);
  assert.deepEqual(c.sent,[]);
});
test("a request filed under an incoming record stays visible through a project's direct paragraph link",async()=>{
  const s=fixture();s.docs[0].items=[];
  s.project.properties.source=link(10);s.project.properties.owner=rel(20);
  s.project.content=[text(33,"Решение "+ref(10))];
  s.answer.content.push(s.request);
  delete s.answer.properties.work;delete s.answer.properties.answer;
  const c=client(s),b=await find(c,10);
  assert.equal(b.scope,"project");assert.deepEqual(b.references,[id(33)]);
  assert.equal((await b.attempt(inspect)).kind,"preview");
  const [closure]=await c.pending({beforeClose:s.answer.id});
  assert.equal(closure.request,id(10));assert.equal(closure.attempt,undefined);
  s.docs[1].items.push(item(40,{source:link(9),status:"Ждём",owner:rel(21)}));
  assert.equal((await b.attempt(inspect,"attempt")).kind,"changed");
  const results=await c.pending();
  assert.equal(results.length,1);assert.equal(results[0].kind,"check");
  assert.deepEqual(c.sent,[]);
});
test("another task claiming the same request cancels an in-flight send and yields one review",async()=>{
  for(const status of ["В плане","В работе","Ждём","Закрыта"])
    for(const sameProject of [true,false])for(const by of ["record","child"])for(const reverse of [true,false]){
      const s=fixture();s.project.content=[text(30,"Решение "+ref(10))];
      s.project.properties.owner=rel(20);
      delete s.answer.properties.work;delete s.answer.properties.answer;
      s.answer.content.push(s.request);s.job.properties.source=link(9);
      s.job.properties.status="Ждём";
      const b=item(31,{status,owner:rel(21),source:link(33),project:rel(sameProject?6:34)});
      if(!sameProject)s.docs[1].items.push(item(34,{status:"В работе",owner:rel(21)}));
      s.docs[0].items.push(b);if(reverse)s.docs[0].items.reverse();
      const c=client(s,{onPrompt:()=>{b.properties.source=link(by==="record"?9:10)}});
      const a=await find(c,10);assert.equal(a.kind,"outcome");
      assert.equal((await a.attempt(inspect,"attempt")).kind,"changed");
      assert.deepEqual(c.sent,[]);
      for(const opt of [{},{beforeClose:s.job.id},{beforeClose:b.id},{beforeClose:s.answer.id}]){
        const all=(await c.pending(opt)).filter(t=>t.request===id(10));
        assert.equal(all.length,1);const [review]=all;
        assert.equal(review.kind,"check");assert.equal(review.attempt,undefined);
        assert.equal(review.matches,undefined);assert.equal(review.employee,undefined);
        assert.deepEqual(new Set(review.conflicts.map(t=>t.card)),new Set([s.job.id,b.id]));
      }
      delete b.properties.source;
      assert.equal((await find(c,10)).employee,id(20));
    }
});
// The same incoming request may be assigned by a link to the whole case or
// to its paragraph. Project and task assignments are independent of page order.
function sharedCase(first,second,reverse=false){
  const request=text("af","**Тест через Дота.** Нужен вывод.");
  const letter=item("ad",{from:"Директор"},request);
  const left=item("a1",{status:"Ждём",owner:rel(20)},text("af1","Решение "+ref("af")));
  const right=item("b1",{status:"В работе",owner:rel(21)},text("af2","Решение "+ref("af")));
  const tasks=[],projects=[left,right];
  function add(kind,parent,n,owner) {
    if(kind==="project")return parent;
    const task=item(n,{status:"В работе",owner:rel(owner),project:rel(parent.id.slice(-2))});
    tasks.push(task);return task;
  }
  const a=add(first,left,"a2",20),b=add(second,right,"b2",21);
  if(reverse){tasks.reverse();projects.reverse();}
  return {a,b,left,right,request,letter,docs:[collection(1,...tasks),collection(2,...projects),
    collection(3,letter),collection(4,staff(20),staff(21))]};
}
test("a task cannot hide a different project's assignment at the terminal or before closure",async()=>{
  for(const first of ["task","project"])for(const second of ["task","project"])
    for(const byA of ["af","ad"])for(const byB of ["af","ad"])
      for(const upper of [false,true])for(const reverse of [false,true])for(const routed of [false,true]){
        const s=sharedCase(first,second,reverse);
        s.a.properties.source=link(byA);
        if(routed)s.letter.properties.work={reference:{blockId:s.a.id.toUpperCase()}};
        const c=client(s,{onPrompt:()=>{s.b.properties.source=link(upper?byB.toUpperCase():byB)}});
        const old=await find(c,"af");
        assert.equal(old.kind,"outcome");assert.equal(old.card,s.a.id);
        const context=[first,second,byA,byB,upper,reverse,routed].join("/");
        assert.equal((await old.attempt(inspect,"attempt")).kind,"changed",context);
        assert.deepEqual(c.sent,[]);
        for(const row of [null,s.a,s.b,s.left,s.right,s.letter]){
          const all=await c.pending(row?{beforeClose:row.id.toUpperCase()}:{});
          assert.equal(all.length,1,context);const [review]=all;
          assert.equal(review.kind,"check");assert.equal(review.request,s.request.id);
          assert.ok(!review.attempt && !review.employee && !review.matches);
          assert.deepEqual(review.conflicts,[{scope:first,card:s.a.id},{scope:second,card:s.b.id}],context);
        }
        delete s.a.properties.source;
        if(routed)delete s.letter.properties.work;
        const fresh=await find(c,"af");assert.equal(fresh.card,s.b.id);
        assert.equal(fresh.employee,id(21));assert.equal((await fresh.attempt(inspect)).kind,"preview");
      }
});
test("a new direct claim on a request inside another case requires review, never a cross-case send",async()=>{
  for(const first of ["task","project"])for(const second of ["task","project"]){
    const s=sharedCase(first,second);
    s.a.content.push(s.letter.content.pop());
    const c=client(s,{onPrompt:()=>{s.b.properties.source=link("AF")}});
    const old=await find(c,"af");
    assert.equal((await old.attempt(inspect,"attempt")).kind,"changed");
    for(const card of [s.a.id,s.b.id]){
      const [r]=await c.pending({beforeClose:card});
      assert.equal(r.kind,"check");
      assert.deepEqual(r.conflicts.map(t=>t.card),[s.a.id,s.b.id]);
      assert.ok(!r.attempt && !r.matches);
    }
    assert.deepEqual(c.sent,[]);
  }
});
test("an assignment on a project and its own task is a single route, even with mixed-case links",async()=>{
  for(const mode of ["source","work","direct"]) {
    const s=sharedCase("task","project");
    s.a.properties.source=link("AD");
    s.a.properties.project=rel("A1");
    if(mode==="source")s.left.properties.source=link("AF");
    if(mode==="work")s.letter.properties.work=link("A2");
    if(mode==="direct")s.a.properties.source=link("AF");
    s.a.properties.result=link("C0");
    s.a.content.push(text("c0","Результат"),text("d0","Отправка "+ref("AF")+" "+ref("C0")));
    const c=client(s),entries=await c.pending();
    assert.equal(entries.length,1,mode);const [a]=entries;
    assert.equal(a.kind,"outcome",mode);assert.equal(a.card,s.a.id);
    assert.equal(a.material,id("c0"));
    assert.equal(await a.matches(id("D0"),id("C0")),true);
    assert.equal((await a.attempt(inspect)).kind,"preview");
    assert.deepEqual(c.sent,[]);
  }
});
test("a paragraph assignment cannot absorb a different request in the same letter",async()=>{
  for(const first of ["task","project"])for(const second of ["task","project"])
    for(const reversed of [false,true])for(const old of [false,true])for(const via of ["Директор","Инвестор"]){
      const s=sharedCase(first,second,reversed);
      s.letter.properties.from=via;
      s.letter.content.push(text("bf","Тест через Дота · Другой вопрос."));
      if(reversed)s.letter.content.reverse();
      s.a.properties.source=link("AF");
      s.right.content=[text("af2","Решение по второй просьбе "+ref("bf"))];
      if(old){s.a.properties.status="Ждём";s.b.properties.status="Ждём";}
      const c=client(s);
      const [a,...rest]=await c.pending();
      assert.equal(a.request,id("af"));assert.equal(a.card,s.a.id);assert.deepEqual(rest,[]);
      assert.equal((await a.attempt(inspect)).kind,"preview");
      s.b.properties.source=link("bf");
      const both=await c.pending();
      assert.equal(both.length,2);
      for(const [req,row,parent,employee,decision] of [
        ["af",s.a,s.left,20,"af1"],["bf",s.b,s.right,21,"af2"]]){
        const one=both.find(t=>t.request===id(req));
        assert.equal(one.kind,"outcome");assert.equal(one.employee,id(employee));
        assert.equal(one.card,row.id);assert.deepEqual(one.references,[id(decision)]);
        assert.equal((await one.attempt(inspect)).kind,"preview");
        for(const target of [row,parent]){
          const scoped=await c.pending({beforeClose:target.id});
          assert.deepEqual(scoped.map(t=>t.request),[id(req)]);
          assert.ok(!scoped[0].attempt);
        }
      }
      assert.equal((await c.pending({beforeClose:s.letter.id})).length,2);
      assert.deepEqual(c.sent,[]);
    }
});
test("the project and its own task agree before deciding whether a response is due",async()=>{
  for(const job of ["af","ad"])for(const group of ["af","ad"])
    for(const status of ["Назначена","В работе","На проверке","На решении","В плане"]){
      const s=sharedCase("task","project");
      s.a.properties.source=link(job);s.a.properties.status=status;
      s.left.properties.source=link(group);s.left.properties.status="В работе";
      const proof=s.left.content.pop(),c=client(s);
      assert.deepEqual(await c.pending(),[]);
      const before=await c.pending({beforeClose:s.a.id});
      assert.equal(before.length,1);assert.equal(before[0].kind,"outcome");
      assert.equal(before[0].scope,"task");assert.equal(before[0].card,s.a.id);
      assert.ok(!before[0].attempt);
      s.left.content.push(proof);
      const entries=await c.pending();
      assert.equal(entries.length,1);
      const [a]=entries;
      assert.equal(a.scope,"task");assert.equal(a.card,s.a.id);assert.equal(a.employee,id(20));
      s.left.content.pop();
      assert.equal((await a.attempt(inspect,"attempt")).kind,"changed");
      assert.deepEqual(c.sent,[]);
    }
});
test("Work naming the parent does not override the task's assignment of an incoming request",async()=>{
  for(const route of ["A1","A2",null])for(const job of ["af","ad"])for(const group of ["af","ad"])
    for(const status of ["Назначена","В работе","На проверке","На решении","В плане"]){
      const s=sharedCase("task","project");
      s.a.properties.source=link(job);s.a.properties.status=status;
      s.left.properties.source=link(group);s.left.properties.status="В работе";
      s.left.properties.owner=rel(21);
      if(route)s.letter.properties.work=link(route);
      const proof=s.left.content.pop(),c=client(s);
      for(const row of [s.a,s.left,s.letter]){
        const closed=await c.pending({beforeClose:row.id});
        assert.deepEqual(closed.map(t=>[t.card,t.employee,t.attempt]),[[s.a.id,id(20),undefined]]);
      }
      assert.deepEqual(await c.pending(),[]);
      s.a.content.push(proof);
      const [entry,...rest]=await c.pending();
      assert.deepEqual(rest,[]);assert.equal(entry.card,s.a.id);
      assert.equal(entry.employee,id(20));assert.equal(entry.scope,"task");
      assert.equal((await entry.attempt(inspect,"attempt")).kind,"submitted");
      assert.equal(c.sent.length,1);assert.equal(c.sent[0].thread,id(40));
      s.a.content.pop();
      assert.equal((await entry.attempt(inspect,"attempt")).kind,"changed");
      assert.equal(c.sent.length,1);assert.deepEqual(await c.pending(),[]);
    }
});
test("an assignment added before input cancels the parent check and preserves separate requests",async()=>{
  for(const reversed of [true,false]){
    const s=sharedCase("task","project",reversed);
    s.left.properties.owner=rel(21);
    s.letter.properties.work=link("A1");
    s.letter.content.push(text("cf","Тест через Дота · Отдельный вопрос"));
    if(reversed)s.letter.content.reverse();
    const c=client(s,{onPrompt:()=>{s.a.properties.source=link("AF")}});
    const prior=await find(c,"af");
    assert.equal(prior.employee,id(21));
    assert.equal((await prior.attempt(inspect,"attempt")).kind,"changed");
    assert.deepEqual(c.sent,[]);
    assert.equal((await find(c,"af")).employee,id(20));
    assert.equal((await find(c,"cf")).employee,id(21));
    s.left.content=[];
    assert.deepEqual((await c.pending()).map(e=>e.request),[id("cf")]);
  }
});
test("reading before closure cannot move a project decision to a task's unrelated calculation",async()=>{
  for(const status of ["Назначена","В работе","На проверке","На решении","В плане"])
    for(const by of ["Тест через Дота · Просьба","Запрос от Теста. Что решили?"])
      for(const sibling of [true,false])for(const reversed of [true,false]){
        const s=fixture(),c=client(s);
        s.request.markdown=by;
        s.job.properties.status=status;
        s.project.properties.owner=rel(21);
        const decision=text(30,"Решение "+ref(10));
        const receipt=text(31,"Передано "+ref(10)+" "+ref(30));
        s.project.content.push(decision,receipt);
        if(reversed)s.project.content.reverse();
        if(!sibling){s.docs[2].items=[];delete s.project.properties.source;}
        for(const beforeClose of [null,s.project.id,s.job.id]){
          const [e,...extra]=await c.pending(beforeClose?{beforeClose}:{});
          assert.deepEqual(extra,[]);assert.equal(e.scope,"project");
          assert.equal(e.card,s.project.id);assert.equal(e.employee,id(21));
          assert.equal(e.material,id(10));
          assert.equal(await e.matches(id(31),id(30)),true);
          assert.equal(await e.matches(id(31),id(11)),false);
          assert.equal(typeof e.attempt,beforeClose?"undefined":"function");
        }
        assert.deepEqual(c.sent,[]);
      }
});
test("a reference to this task's request and result stays with the task in all views",async()=>{
  for(const where of ["job","project","answer"])for(const status of ["В работе","В плане","На проверке"]){
    const s=fixture(),c=client(s);
    s.project.properties.owner=rel(21);s.job.properties.status=status;
    s[where].content.push(text(30,"Передано "+ref(10)+" "+ref(11)));
    const [active]=await c.pending();
    for(const beforeClose of [null,s.project.id,s.job.id]){
      const [e,...extra]=beforeClose?await c.pending({beforeClose}):[active];
      assert.deepEqual(extra,[]);assert.equal(e.scope,"task");
      assert.equal(e.card,s.job.id);assert.equal(e.employee,id(20));
      assert.equal(await e.matches(id(30),id(11)),true);
    }
    s[where].content.pop();
    assert.equal((await active.attempt(inspect,"attempt")).kind,"changed");
    assert.deepEqual(c.sent,[]);
  }
});
test("a resource question citing a child result cannot claim a distinct project decision",async()=>{
  for(const status of ["Назначена","В работе","На проверке","На решении","В плане"])
    for(const recorded of [true,false]){
      const s=twoRequests(),c=client(s);
      s.pending.properties.status=status;
      s.pending.content.push(text(35,"Вопрос коллеге по "+ref(25)+" в рамках "+ref(22)));
      if(recorded)s.project.content.push(text(36,"Отправлено "+ref(22)+" "+ref(23)));
      for(const row of [null,s.project,s.pending]){
        const q=await c.pending(row?{beforeClose:row.id}:{});
        const result=q.filter(e=>e.request===id(22));
        assert.equal(result.length,1);const [e]=result;
        assert.equal(e.scope,"project");assert.equal(e.employee,id(20));
        assert.equal(await e.matches(id(36),id(23)),recorded);
        assert.equal(typeof e.attempt,row?"undefined":"function");
      }
      assert.deepEqual(c.sent,[]);
    }
});
function continuation(){
  const s=fixture();
  s.project.properties.owner=rel(20);
  s.project.properties.tasks.relations.push(...rel(30).relations);
  s.next=item(30,{project:rel(6),source:link(10),owner:rel(20),assignee:rel(21),
    status:"В работе"},text(31,"Продолжить по "+ref(10)));
  s.job.content.push(text(32,"Ответ "+ref(10)+" "+ref(11)));
  s.docs[0].items.push(s.next);return s;
}
test("successive tasks for one project owner keep each reply tied to its material",async()=>{
  for(const reversed of [true,false])for(const status of ["Назначена","В работе","На проверке","На решении","Ждём","Закрыта"]){
    const s=continuation();s.next.properties.status=status;
    if(reversed)s.docs[0].items.reverse();
    const c=client(s);
    for(const step of [0,1,2]){
      if(step===1){s.next.properties.result=link(33);s.next.content.push(text(33,"Новый результат"))}
      if(step===2)s.project.content.push(text(34,"Новый ответ "+ref(10)+" "+ref(33)));
      for(const row of [null,s.project,s.job,s.next]){
        const [q,...rest]=await c.pending(row?{beforeClose:row.id}:{});
        assert.deepEqual(rest,[]);assert.equal(q.kind,"outcome");assert.equal(q.card,s.project.id);
        assert.equal(q.material,s.request.id);assert.equal(q.employee,id(20));
        assert.deepEqual(q.tasks,[{card:id(5),result:id(11)},{card:id(30),result:step?id(33):null}]);
        assert.equal(await q.matches(id(32),id(11)),true);
        assert.equal(await q.matches(id(32),id(33)),false);
        assert.equal(await q.matches(id(34),id(11)),false);
        assert.equal(await q.matches(id(34),id(33)),step===2);
        if(row)assert.equal(q.attempt,undefined);
        else assert.equal((await q.attempt(x=>{assert.deepEqual(x.tasks,q.tasks);return inspect(x)})).kind,"preview");
      }
    }
    assert.deepEqual(c.sent,[]);
  }
});
test("a second task may not hide a change of owner, version, membership or decision during a transfer",async()=>{
  for(const edit of [
    s=>s.project.properties.owner=rel(21),s=>s.next.properties.owner=rel(21),
    s=>delete s.job.properties.owner,s=>s.next.properties.project=rel(35),
    s=>s.job.properties.version="v8",s=>s.job.content[0].markdown+=" изм.",
    s=>s.next.properties.source=link(36),s=>s.next.properties.result=link(37),
    s=>s.next.properties.status="неизвестно",s=>s.docs[0].items.pop(),
    s=>s.docs[1].items.push(item(35,{status:"В работе",tasks:rel(30),owner:rel(20)})),
    s=>s.docs[0].items.push(item(35,{status:"В плане",owner:rel(20),project:rel(6),source:link(10)}))
  ]){
    const s=continuation(),c=client(s,{onPrompt:()=>edit(s)});
    const [q]=await c.pending();assert.equal(q.kind,"outcome");
    assert.equal((await q.attempt(inspect,"attempt")).kind,"changed");
    assert.equal(await q.matches(id(32),id(11)),false);
    assert.deepEqual(c.sent,[]);
  }
});
test("a shared project question still needs review for different owners or ambiguous records",async()=>{
  for(const edit of [s=>s.next.properties.owner=rel(21),s=>delete s.job.properties.owner,
    s=>s.project.properties.owner=rel(21),s=>s.next.properties.owner.relations.push(...rel(21).relations),
    s=>s.next.properties.project=rel(40),s=>s.next.properties.result=link(11),
    s=>s.next.properties.status="broken",s=>s.project.properties.status="broken",
    s=>s.docs[1].items.push(item(35,{status:"В работе",tasks:rel(30),owner:rel(20)}))]){
    const s=continuation();edit(s);const c=client(s);
    const [q,...rest]=await c.pending();assert.deepEqual(rest,[]);assert.equal(q.kind,"check");
    assert.equal(q.matches,undefined);assert.equal(q.attempt,undefined);assert.equal(q.employee,undefined);
    assert.ok([5,30].every(n=>q.conflicts.some(t=>t.card===id(n))));
    assert.deepEqual(c.sent,[]);
  }
});
test("a confirmed staff signature is not another decision on the request",async()=>{
  for(const name of [20,21,22])for(const where of ["job","project","answer"])
    for(const status of ["Назначена","В работе","На проверке","На решении","В плане","Закрыта"])
      for(const leading of [false,true]){
        const s=fixture();s.job.properties.status=status;s.project.properties.owner=rel(21);
        s.docs[3].items.push(staff(22));
        const signature="[Peer"+name+"](block://"+id(name)+")";
        const msg="Ответ "+ref(10)+" "+ref(11);
        const receipt=text(35,leading?signature+" · "+msg:msg+" · "+signature);
        s[where].content.push(receipt);
        const c=client(s);
        for(const row of [null,s.project,s.job]){
          const [q,...rest]=await c.pending(row?{beforeClose:row.id}:{});
          assert.deepEqual(rest,[]);assert.equal(q.kind,"outcome");assert.equal(q.employee,id(20));
          assert.equal(await q.matches(id(35),id(11)),true);
          assert.equal(await q.matches(id(35),id(name)),false);
          if(row)assert.equal(q.attempt,undefined);
          else assert.equal((await q.attempt(inspect)).kind,"preview");
        }
        receipt.markdown+=" "+ref(98);
        const [q]=await c.pending();assert.equal(q.kind,"check");
        assert.deepEqual(new Set(q.conflicts.map(t=>t.card)),new Set([s.job.id,s.project.id]));
        assert.deepEqual(c.sent,[]);
      }
});
test("a name cannot stand in for the staff record and a missing target stays disputed",async()=>{
  for(const edit of [s=>s.docs[3].items.pop(),s=>s.receipt.markdown+=" "+ref(42),
    s=>s.receipt.markdown=s.receipt.markdown.replace(id(22),id(42))]){
    const s=fixture();s.job.properties.status="В работе";s.project.properties.owner=rel(21);
    s.docs[3].items.push(staff(22));
    s.receipt=text(35,"[Peer22](block://"+id(22)+") · Передал "+ref(10)+" "+ref(11));
    s.job.content.push(s.receipt);
    const c=client(s,{onPrompt:()=>edit(s)});
    const [old]=await c.pending();assert.equal(old.kind,"outcome");
    assert.equal((await old.attempt(inspect,"attempt")).kind,"changed");
    const [q]=await c.pending();assert.equal(q.kind,"check");
    assert.equal(q.attempt,undefined);assert.equal(q.matches,undefined);assert.deepEqual(c.sent,[]);
  }
});
test("the receipt's own project, task and signers do not conceal a distinct decision",async()=>{
  const s=fixture();s.job.properties.status="На проверке";s.project.properties.owner=rel(21);
  const note=text(35,ref(20)+" · "+ref(6)+" · "+ref(5)+" · "+ref(21)+" ответ "+ref(10)+" "+ref(11));
  s.job.content.push(note);const c=client(s);
  const [q]=await c.pending();assert.equal(q.kind,"outcome");assert.equal(q.employee,id(20));
  assert.equal(await q.matches(id(35),id(11)),true);
  note.markdown+=" "+ref(36);
  for(const present of [false,true]){
    if(present)s.project.content.push(text(36,"Решение "+ref(10)));
    const [review]=await c.pending();assert.equal(review.kind,"check");
    assert.equal(review.attempt,undefined);
  }
  assert.deepEqual(c.sent,[]);
});
test("a mixed citation survives unrelated mentions and disappearance of the other decision",async()=>{
  for(const status of ["Назначена","В работе","На проверке","На решении","В плане","Закрыта"])
    for(const where of ["job","project","answer"])for(const question of [false,true])
      for(const missing of [false,true])for(const reversed of [true,false]){
        const s=fixture();s.job.properties.status=status;s.project.properties.owner=rel(21);
        const sent=text(35,"Ответ "+ref(10)+" "+ref(11));
        if(!missing)s.project.content.push(text(34,"Решение по "+ref(10)+" с расчётом "+ref(11)));
        s[where].content.push(sent);
        const c=client(s,{onPrompt:()=>{
          sent.markdown+=" "+ref(34);
          if(question)s.job.content.push(text(36,"Когда срок по "+ref(10)+"?"));
          if(reversed)for(const card of [s.job,s.project,s.answer])card.content.reverse();
        }});
        const [prev]=await c.pending();assert.equal(prev.employee,id(20));
        assert.equal((await prev.attempt(inspect,"attempt")).kind,"changed");
        for(const row of [null,s.project,s.job]){
          const [q,...rest]=await c.pending(row?{beforeClose:row.id}:{});
          assert.deepEqual(rest,[]);assert.equal(q.kind,"check");
          assert.equal(q.attempt,undefined);assert.equal(q.matches,undefined);assert.equal(q.employee,undefined);
          assert.deepEqual(new Set(q.conflicts.map(t=>t.card)),new Set([s.job.id,s.project.id]));
        }
        assert.deepEqual(c.sent,[]);
      }
});
test("a calculation attached to a separate decision cannot silently reassign the request",async()=>{
  for(const status of ["Назначена","В работе","На проверке","На решении","В плане"])
    for(const reversed of [true,false])for(const where of ["job","project","answer"])
      for(const citesRequest of [true,false]){
        const s=fixture();
        s.project.properties.owner=rel(21);s.job.properties.status=status;
        const discussion=text(33,"Вопрос "+ref(10)+" "+ref(11));
        const decision=text(34,"Решение "+(citesRequest?ref(10):"")+" "+ref(11));
        const receipt=text(35,"Ответ "+ref(10)+" "+ref(34)+" с расчётом");
        s.job.content.push(discussion);s.project.content.push(decision);
        s[where].content.push(receipt);
        if(reversed)for(const card of [s.job,s.project,s.answer])card.content.reverse();
        const c=client(s,{onPrompt:()=>{receipt.markdown+=" "+ref(11)}});
        const [old]=await c.pending();
        assert.equal(old.scope,"project");assert.equal(old.employee,id(21));
        assert.equal(await old.matches(id(35),id(34)),true);
        assert.equal((await old.attempt(inspect,"attempt")).kind,"changed");
        assert.equal(await old.matches(id(35),id(34)),false);
        for(const beforeClose of [null,s.project.id,s.job.id]){
          const [review,...rest]=await c.pending(beforeClose?{beforeClose}:{});
          assert.deepEqual(rest,[]);assert.equal(review.kind,"check");
          assert.equal(review.attempt,undefined);assert.equal(review.employee,undefined);
          assert.equal(review.matches,undefined);
          assert.deepEqual(new Set(review.conflicts.map(x=>x.card)),new Set([s.job.id,s.project.id]));
        }
        assert.deepEqual(c.sent,[]);
      }
});
test("uncertain project routing and incomplete collections cannot authorize a recovery",async()=>{
  for(const edit of [s=>delete s.project.properties.owner,
    s=>s.project.properties.owner.relations.push({blockId:id(21)}),
    s=>s.project.properties.status="???",s=>s.other.indentationLevel=1]){
    const s=twoRequests();edit(s);
    const a=await find(client(s));
    assert.equal(a.kind,"check");assert.equal(a.attempt,undefined);
  }
  for(const edit of [s=>delete s.project.content,s=>s.docs[0].view=id(100),
    s=>s.project.content.push(s.request),s=>s.project.content.push(text(11,"same id"))]){
    const s=twoRequests();edit(s);
    await assert.rejects(client(s).pending(),/incomplete outcome/);
  }
});

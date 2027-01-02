import {test} from "node:test";
import {strict as assert} from "node:assert";
import {readFileSync} from "node:fs";

const factory=Function("return "+readFileSync(new URL("../lib/checkpoint-queue.js",import.meta.url),"utf8"))();
const id=n=>"bbbbbbbb-0000-0000-0000-"+String(n).padStart(12,"0");
const board=id(1),projects=id(2),staff=id(3);
const time="2028-05-05T13:40:00.000Z";
const prefix="До 16:40 МСК 5 мая";
const note="не выводить это описание";
const title="Искра";
const person={id:id(10),title};
const make=(next,n=20)=>({type:"collectionItem",id:id(n),
  properties:{status:"Ждём",owner:{relations:[{blockId:id(10),title}]},next},content:[]});
const message=(date="2028-05-05",n=30)=>({type:"text",id:id(n),
  markdown:"[Искра](block://"+id(10)+") · [5 мая](date://"+date+")\n"+prefix.replace("5 мая","[5 мая](date://"+date+")")+" вернусь к разбору."});
const line=prefix+" 2028 Искра сверит "+note+".";
const accept=({job,owner,at,source})=>({open:true,card:job.id,owner:owner.id,at,source});

function setup(next=line){
  const job=make(next);
  const a={id:board,type:"collection",items:[]},b={id:projects,type:"collection",items:[job]};
  const reads=[],sent=[];
  let now=Date.parse(time)-20*60000,who={...person},reply;
  const io={read:async queries=>{
    reads.push(queries);
    return queries.map(q=>structuredClone([a,b,...a.items,...b.items].find(t=>t.id===q.id)));
  },send:async(data,current,mode)=>{
    if(!await current(structuredClone(job),who))return {kind:"changed"};
    if(mode==="preview")return {kind:"preview"};
    sent.push(data);
    return reply || {kind:"submitted"};
  },write:()=>assert.fail("no edits")};
  const scan=factory(io,{board,projects,staff,now:()=>now});
  return {a,b,job,reads,sent,who,scan,advance:n=>{now+=n;},retry:r=>{reply=r;}};
}

test("by a fixed Moscow time includes the two preceding ten-minute checks, not before",async()=>{
  const f=setup(),before=structuredClone(f.b);
  f.advance(-1);assert.deepEqual(await f.scan(),[]);
  f.advance(1);const [row]=await f.scan();
  assert.equal(row.kind,"due");assert.equal(row.at,time);
  assert.equal(row.employee,id(10));assert.equal(row.source,f.job.id);
  assert.equal((await row.attempt(accept)).kind,"preview");
  assert.deepEqual(f.b,before);assert.equal(f.sent.length,0);
  assert.ok(!JSON.stringify(row).includes(note));
  f.advance(30*60000);assert.equal((await f.scan())[0].at,time);
});

test("at an exact time does not permit early contact, including across midnight",async()=>{
  const f=setup("В 00:01 МСК 6 мая 2028 Искра сверит документ.");
  f.a.items.push(f.b.items.pop());
  f.advance((7*60+41)*60000-1);assert.deepEqual(await f.scan(),[]);
  f.advance(1);assert.equal((await f.scan())[0].at,"2028-05-05T21:01:00.000Z");
});

test("an event, feedback, a due field, an archived case and dates in the body are not reminders",async()=>{
  const f=setup("После отклика обсудим условия. "+line);
  f.job.content.push(message());f.job.properties.due="2028-05-05";
  for(const [i,s] of ["Назначена","В работе","Закрыта","В плане","Отменена","Завершён","Остановлен"].entries()){
    const item=make(line,60+i);item.properties.status=s;f.a.items.push(item);
  }
  assert.deepEqual(await f.scan(),[]);
  assert.deepEqual(f.reads,[[{id:board,depth:1},{id:projects,depth:1}]]);
  assert.equal(f.sent.length,0);
});

const inspect={inspectHolds:true};
const act=({job,owner,related})=>({open:true,card:job.id,owner:owner.id,cause:"unassigned",
  checked:related.map(t=>t.id)});
function early(next=line){
  const f=setup(next);
  f.advance(-2*3600000);
  f.a.items.push({id:id(70),type:"collectionItem",content:[],
    properties:{project:{relations:[{blockId:id(20)}]},status:"В плане"}});
  return f;
}

test("the reason for a hold can be checked immediately without advancing the scheduled reminder",async()=>{
  const f=early(),before=structuredClone(f.b);
  assert.deepEqual(await f.scan(),[]);
  f.reads.length=0;
  const [r]=await f.scan(inspect);
  assert.equal(r.kind,"hold");assert.equal(r.card,f.job.id);
  assert.equal(r.employee,id(10));assert.deepEqual(r.related,[id(70)]);
  assert.equal(f.reads.length,1);assert.equal(f.reads[0].length,2);
  assert.equal(JSON.stringify(r).includes(note),false);
  for(const verdict of [()=>true,()=>false,accept,x=>({...act(x),cause:"deadline"}),
    x=>({...act(x),checked:[]}),x=>({...act(x),checked:[id(71)]}),
    x=>({...act(x),open:false}),x=>({...act(x),card:id(2)}),x=>({...act(x),owner:id(22)})]){
    assert.equal((await r.attempt(verdict,"attempt")).kind,"changed");
  }
  for(const cause of ["unassigned","ready","decision"])
    assert.equal((await r.attempt(x=>({...act(x),cause}))).kind,"preview");
  assert.deepEqual(f.b,before);assert.equal(f.sent.length,0);
  f.advance(2*3600000);
  assert.equal((await r.attempt(act,"attempt")).kind,"changed");
  assert.deepEqual((await f.scan(inspect)).map(t=>t.kind),["due"]);
  assert.equal(f.sent.length,0);
});

test("the reason for a by-date hold does not depend on the owner's verb",async()=>{
  for(const action of ["рассмотрит только новые отметки","проверит готовность","уточнит решение у коллег"]){
    const f=early(prefix+" 2028 Искра "+action+".");
    const normal=await f.scan();assert.ok(normal.every(x=>!x.attempt));
    const [item]=await f.scan(inspect);
    assert.equal(item.kind,"hold");assert.equal(item.employee,id(10));
    assert.deepEqual(item.related,[id(70)]);
    assert.equal((await item.attempt(()=>false,"attempt")).kind,"changed");
    assert.equal((await item.attempt(accept,"attempt")).kind,"changed");
    assert.equal((await item.attempt(act)).kind,"preview");
    f.advance(3*3600000);
    assert.ok((await f.scan()).every(x=>!x.attempt));
    assert.equal((await f.scan(inspect))[0].kind,"hold");
    f.a.items[0].properties.status="В работе";
    assert.equal((await item.attempt(act,"attempt")).kind,"changed");
    assert.deepEqual(f.sent,[]);
  }
});
test("a nonstandard action must never bypass exact start, date or owner checks",async()=>{
  const alt=line.replace("сверит","рассмотрит");
  for(const next of [alt.replace("До","В"),alt.replace("5 мая","31 февраля"),
    alt.replace("16:40","26:40"),alt.replace("МСК","UTC"),alt.replace(title,"Сосед"),
    alt.replace(note+".",""),alt.replace("2028 ",""),alt.replace("2028","вчера")]){
    const f=early(next);for(const opts of [{},inspect])assert.ok((await f.scan(opts)).every(x=>!x.attempt));
  }
});
test("a real external event never produces a message merely because the owner has a review date",async()=>{
  for(const next of ["При обычном отклике",line]){
    const f=early(next),[r]=await f.scan(inspect);
    assert.equal(r.kind,"hold");
    const res=await r.attempt(({related})=>{
      assert.equal(related[0].properties.status,"В плане");
      return false;
    },"attempt");
    assert.equal(res.kind,"changed");assert.deepEqual(f.sent,[]);
  }
  const f=early(line.replace("До","В"));
  assert.deepEqual(await f.scan(inspect),[]);
  f.advance(140*60000);
  assert.deepEqual((await f.scan(inspect)).map(t=>t.kind),["due"]);
  await assert.rejects(f.scan({inspectHolds:"yes"}));
  await assert.rejects(f.scan({unknown:true}));
});

test("the parent sees a waiting child with no owner without assigning work for it",async()=>{
  const f=early();
  f.a.items[0].properties.status="Ждём";
  const [unassigned,project]=await f.scan(inspect);
  assert.deepEqual(unassigned,{kind:"check",card:id(70)});
  assert.equal(project.kind,"hold");
  assert.equal((await project.attempt(({related})=>{
    assert.equal(related[0].properties.status,"Ждём");
    return false;
  },"attempt")).kind,"changed");
  assert.equal(f.sent.length,0);
});

test("a busy channel is retried by a new pass only while the same gap is present",async()=>{
  const f=early();
  f.retry({kind:"retry",detail:"busy",retryAfter:16});
  const [first]=await f.scan(inspect);
  assert.equal((await first.attempt(act,"attempt")).kind,"retry");
  assert.equal(f.sent[0].text.includes(note),false);
  assert.equal(f.sent[0].employee,id(10));
  f.advance(600000);f.retry(null);
  const [second]=await f.scan(inspect);
  assert.equal((await second.attempt(act,"attempt")).kind,"submitted");
  f.a.items[0].properties.status="На решении";
  assert.equal((await second.attempt(act,"attempt")).kind,"changed");
  const [third]=await f.scan(inspect);
  assert.equal((await third.attempt(({related})=>related[0].properties.status==="На решении"?
    false:assert.fail(),"attempt")).kind,"changed");
  assert.equal(f.sent.length,2);
});

test("a new decision, a handoff, a missing case or work already started cancels the queued check",async()=>{
  for(const edit of [
    f=>f.job.properties.owner.relations[0].blockId=id(60),
    f=>f.job.properties.status="В работе",f=>f.job.properties.next+=" Новые данные.",
    f=>f.job.metadata={lastModifiedAt:"2028-05-05T13:00:00Z"},
    f=>f.a.items[0].properties.status="В работе",
    f=>f.a.items[0].properties.assignee={relations:[{blockId:id(85)}]},
    f=>f.a.items.push({...structuredClone(f.a.items[0]),id:id(80)}),
    f=>f.a.items.pop(),f=>f.b.items.pop(),f=>f.who.title="Сосед",f=>f.who.id=id(99)]){
    const f=early(),[r]=await f.scan(inspect);edit(f);
    assert.equal((await r.attempt(act,"attempt")).kind,"changed");
    assert.equal(f.sent.length,0);
  }
});

test("a paragraph-only decision on a related card invalidates an early reminder without a header edit",async()=>{
  for(const edit of [
    b=>b.content.push(message()),b=>b.content[0].markdown+=" Поручено.",
    b=>b.content.pop(),b=>delete b.content,b=>b.content.push({...b.content[0]})]){
    const f=early();
    const child=f.a.items[0];
    child.content.push(message("2028-05-05",91));
    const [r]=await f.scan(inspect);
    assert.equal((await r.attempt(input=>{
      assert.equal(input.related[0].content[0].id,id(91));
      return act(input);
    })).kind,"preview");
    edit(child);
    assert.equal((await r.attempt(()=>assert.fail("outdated decision"),"attempt")).kind,"changed");
    assert.equal(f.sent.length,0);
  }
});
test("a partial read of related decisions is for inspection only",async()=>{
  for(const edit of [b=>delete b.content,b=>b.content.push(message(),message())]){
    const f=early();edit(f.a.items[0]);
    const [r]=await f.scan(inspect);
    assert.equal(r.kind,"check");assert.equal(r.attempt,undefined);
  }
});
test("a waiting task requires a current decision on the parent and sibling work, ignoring unrelated edits",async()=>{
  const f=early("Нужны ресурсы"),task=f.job;
  const parent={id:id(72),type:"collectionItem",content:[],properties:{status:"В работе",
    tasks:{relations:[{blockId:task.id},{blockId:id(70)}]}}};
  f.a.items.push(f.b.items.pop());f.b.items.push(parent);
  delete f.a.items[0].properties.project;
  const other=make("Потом",74);other.properties.status="Закрыта";f.a.items.push(other);
  const r=(await f.scan(inspect)).find(t=>t.card===task.id);
  assert.deepEqual(new Set(r.related),new Set([parent.id,id(70)]));
  other.properties.status="Отменена";
  f.a.items.reverse();
  assert.equal((await r.attempt(act)).kind,"preview");
  parent.properties.status="Остановлен";
  assert.equal((await r.attempt(act,"attempt")).kind,"changed");
  assert.equal(f.sent.length,0);
});

test("invalid promises, absent owners and broken relationships cannot trigger an early contact",async()=>{
  for(const edit of [f=>f.job.properties.next=line.replace("До","В").replace("2028","сегодня"),
    f=>f.job.properties.next=line.replace(title,"Сосед"),
    f=>delete f.job.properties.owner,f=>f.job.properties.owner.relations.push({blockId:id(50)}),
    f=>f.job.properties.tasks={relations:[{blockId:id(999)}]}]){
    const f=early();edit(f);
    assert.ok((await f.scan(inspect)).every(t=>!t.attempt));
  }
});

test("missing year needs the owner's single matching dated decision, never the current year",async()=>{
  const f=setup(prefix+" Искра сверит условия.");
  const passive=async()=>assert.equal((await f.scan())[0].attempt,undefined);
  await passive();
  const proof=message();f.job.content.push(proof);
  const [row]=await f.scan();assert.equal(row.at,time);assert.equal(row.source,proof.id);
  assert.equal((await row.attempt(accept)).kind,"preview");
  f.job.content.push(message("2029-05-05",31));
  await passive();assert.equal((await row.attempt(accept,"attempt")).kind,"changed");
  f.job.content.pop();
  for(const markdown of [proof.markdown.replace(id(10),id(99)),"> "+proof.markdown,
    proof.markdown.replace("До 16:40","В 16:40"),proof.markdown.replace("До 16:40","До 16:41"),
    proof.markdown.replaceAll("-05-05","-05-06"),proof.markdown.replace("До 16:40","")]){
    f.job.content[0]={...proof,markdown};await passive();
  }
  assert.equal(f.sent.length,0);
});

test("invalid dates, an uncertain actor, several owners and missing specifics cannot submit",async()=>{
  for(const next of [line.replace("5 мая","31 февраля"),line.replace("16:40","25:10"),
    line.replace("МСК","UTC"),line.replace("Искра","Сосед"),line.replace("сверит","обсудит"),
    line.replace("2028","вчера"),line.replace(note+".","")]){
    const f=setup(next);assert.ok((await f.scan()).every(t=>!t.attempt));
  }
  for(const rel of [[],[{blockId:id(10)},{blockId:id(11)}],[{blockId:"?",title}]]){
    const f=setup();f.job.properties.owner.relations=rel;
    assert.ok((await f.scan()).every(t=>!t.attempt));
  }
});

test("a fresh decision about the exact card, owner, source and time is mandatory",async()=>{
  const f=setup();const [row]=await f.scan();
  for(const field of ["card","source","at","owner","open"]){
    const outcome=await row.attempt(x=>({...accept(x),[field]:null}),"attempt");
    assert.equal(outcome.kind,"changed");
  }
  assert.equal((await row.attempt(()=>true,"attempt")).kind,"changed");
  await assert.rejects(row.attempt(accept,"submit"));
  assert.equal(f.sent.length,0);
});

test("recheck the live case and person, even while waiting to send",async()=>{
  for(const change of [f=>f.job.properties.next+=" Изменилось.",
    f=>f.job.properties.status="Закрыта",f=>f.job.properties.owner.relations[0].blockId=id(77),
    f=>f.who.title="Сосед",f=>f.who.id=id(99),f=>f.job.id=id(99),f=>f.advance(-1)]){
    const f=setup(),[row]=await f.scan();change(f);
    assert.equal((await row.attempt(accept,"attempt")).kind,"changed");
    assert.equal(f.sent.length,0);
  }
});

test("busy does not delete the commitment or forward case text, completion removes it",async()=>{
  const f=setup();f.retry({kind:"retry",detail:"busy",retryAfter:85});
  let [row]=await f.scan();
  assert.equal((await row.attempt(accept,"attempt")).retryAfter,85);
  f.advance(10*60000);f.retry(null);[row]=await f.scan();
  assert.equal((await row.attempt(accept,"attempt")).kind,"submitted");
  assert.equal(f.sent.length,2);assert.deepEqual(f.sent[0],f.sent[1]);
  assert.equal(f.sent[0].employee,id(10));assert.equal(f.sent[0].staff,staff);
  assert.ok(!JSON.stringify(f.sent).includes(note));
  f.job.properties.next="При следующем обычном вопросе.";
  assert.deepEqual(await f.scan(),[]);
});

test("two unrelated commitments with the same time and owner remain distinct",async()=>{
  const f=setup();f.a.items.push(make(line,21));
  assert.deepEqual((await f.scan()).map(x=>x.card).sort(),[id(20),id(21)]);
});

test("a partial, repeated or filtered snapshot is not an empty queue",async()=>{
  for(const change of [f=>f.a.items.push(f.job),f=>delete f.a.items,
    f=>f.b.view=id(50),f=>delete f.job.properties,f=>f.advance(NaN)]){
    const f=setup();change(f);await assert.rejects(f.scan());assert.equal(f.sent.length,0);
  }
});

test("the old link still working after removal or a move must not start a review",async()=>{
  for(const replace of [[],[make(line+" Условия изменились.")],[make(line),make(line)]]){
    const f=setup(),[row]=await f.scan();f.b.items=replace;
    assert.equal((await row.attempt(accept,"attempt")).kind,"changed");
    assert.equal(f.sent.length,0);
  }
});

test("a yearless promise cannot use quoted evidence, a look-alike or a misleading signature",async()=>{
  for(const edit of [s=>s.replace("Искра","Сосед"),s=>s.replace("\n","\n> "),
    s=>s.replace("До 16:40","НеДо 16:40"),s=>s.replace("\n","\n`")+"`",
    s=>s.replace("\n","\n~~Ранее. ")+"~~",s=>s.replace("\n","\n~Ранее. ")+"~"]){
    const f=setup(prefix+" Искра сверит условия.");
    const b=message();b.markdown=edit(b.markdown);f.job.content.push(b);
    assert.deepEqual(await f.scan(),[{kind:"check",card:f.job.id}]);
  }
});

test("styling either of two review years never resolves their ambiguity",async()=>{
  const styles=[
    s=>s, s=>"**"+s+"**", s=>"_"+s+"_", s=>s.replace("16:40","**16:40**"),
    s=>s.replace("5 мая","*5 мая*"),s=>s.replaceAll(" ","\u00a0")
  ];
  for(const by of ["До","В"])for(const table of ["task","project"])
    for(const style of styles)for(const order of [false,true])for(const offset of [0,1])
      for(const emphasis of ["","**"]){
      const f=setup(prefix.replace("До",by)+" Искра сверит условия.");
      f.advance(20*60000);
      if(table==="task")f.a.items.push(f.b.items.pop());
      const variants=["2028-05-05","2029-05-05"].map((date,i)=>{
        const b=message(date,30+i);
        const [author,body]=b.markdown.replace("До",by).split("\n");
        b.markdown=i===offset ? emphasis+author+emphasis+"\n"+style(body) : author+"\n"+body;
        return b;
      });
      f.job.content=order?variants.reverse():variants;
      assert.deepEqual(await f.scan(),[{kind:"check",card:f.job.id}]);
      assert.deepEqual(f.sent,[]);
    }
});

test("one clearly signed time survives emphasis and a late competing year stops a queued attempt",async()=>{
  const f=setup(prefix+" Искра сверит условия.");
  const a=message();
  a.markdown=a.markdown.replace("До 16:40","**До 16:40**").replace("[Искра]","[**Искра**]");
  f.job.content.push(a);
  const [row]=await f.scan();assert.equal(row.at,time);
  assert.equal((await row.attempt(accept)).kind,"preview");
  const b=message("2029-05-05",31);
  b.markdown=b.markdown.replace("До 16:40","**До 16:40")+"**";
  f.job.content.push(b);
  assert.equal((await row.attempt(accept,"attempt")).kind,"changed");
  assert.equal(f.sent.length,0);
});

test("a conflicting calendar year vetoes both discovery and retry before any styling or signature check",async()=>{
  const styles=[
    s=>"<callout>"+s+"</callout>",s=>"<caption>"+s+"</caption>",
    s=>s.replace("Искра","<color value=\"red\">Искра</color>"),
    s=>s.replace("[Искра]","==[Искра]=="),
    s=>"<highlight color=\"blue\">"+s+"</highlight>",
    s=>"  <callout>\n**"+s+"**\n</callout>",s=>"### "+s,
    s=>"<unknown>"+s+"</unknown>",s=>s.replace(id(10),id(99)),s=>"> "+s
  ];
  for(const by of ["До","В"])for(const table of ["task","project"])
    for(const style of styles)for(const order of [false,true])for(const offset of [0,1]){
      const f=setup(prefix.replace("До",by)+" Искра сверит условия.");
      if(table==="task")f.a.items.push(f.b.items.pop());
      f.advance(20*60000);
      const a=message(),b=message("2029-05-05",31);
      for(const block of [a,b])block.markdown=block.markdown.replace("До",by);
      f.job.content=[a];
      const [row]=await f.scan();assert.equal(row.kind,"due");
      const changed=[a,b][offset];changed.markdown=style(changed.markdown);
      f.job.content=order?[b,a]:[a,b];
      assert.deepEqual(await f.scan(),[{kind:"check",card:f.job.id}]);
      assert.equal((await row.attempt(accept,"attempt")).kind,"changed");
      assert.deepEqual(f.sent,[]);
    }
});

test("one visible signed callout supports a review, another year in a child allows inspection only",async()=>{
  const f=setup(prefix+" Искра сверит условия.");
  const a=message();
  a.markdown="<callout>\n"+a.markdown.replace("[Искра]","[<color value=\"red\">Искра</color>]")+"\n</callout>";
  f.job.content.push(a);
  const [row]=await f.scan();assert.equal(row.at,time);
  assert.equal((await row.attempt(accept)).kind,"preview");
  f.job.content.push({type:"page",id:id(70),content:[message("2029-05-05",31)]});
  assert.deepEqual(await f.scan(),[{kind:"check",card:f.job.id}]);
  assert.equal((await row.attempt(accept,"attempt")).kind,"changed");
  assert.equal(f.sent.length,0);
});

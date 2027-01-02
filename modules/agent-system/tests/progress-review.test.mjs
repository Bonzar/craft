import {test} from "node:test";
import {strict as assert} from "node:assert";
import {readFileSync} from "node:fs";

const factory=Function("return "+readFileSync(new URL("../lib/progress-review.js",import.meta.url),"utf8"))();
const id=n=>"aaaaaaaa-0000-0000-0000-"+String(n).padStart(12,"0");
const rel=(...ids)=>({relations:ids.map(n=>({blockId:id(n)}))});
const link=n=>"["+n+"](block://"+id(n)+")";
const text=(n,markdown)=>({id:id(n),type:"text",markdown});
const item=(n,status,p={},content=[])=>({id:id(n),type:"collectionItem",
  properties:{owner:rel(101),status,...p},content});
const scope={board:id(1),projects:id(2),stages:id(3)};
const note="internal material that should never appear in the report";
function setup(){
  const task=item(10,"В работе",{started:"2026-03-01",assignee:rel(102),project:rel(20),stage:rel(30)});
  const project=item(20,"В работе",{goal:note,stages:rel(30),tasks:rel(10)});
  const stage=item(30,"В работе",{outcome:note,project:rel(20),tasks:rel(10)});
  const data=[task,project,stage].map((row,i)=>({type:"collection",id:id(i+1),items:[row]}));
  const reads=[];
  const io={read:async queries=>{reads.push(queries);return data;},
    send:()=>assert.fail("no messaging"),write:()=>assert.fail("no edits")};
  return {data,task,project,stage,reads,io,scan:factory(io,scope)};
}
const find=(rows,n)=>rows.find(r=>r.id===id(n));
const has=(rows,n,why)=>assert.ok(find(rows,n)?.signals.includes(why),n+" "+why);

test("one complete unfiltered read, no claims and no changes even on repeated runs",async()=>{
  const f=setup(),before=structuredClone(f.data);
  assert.deepEqual(await f.scan(),[]);
  assert.deepEqual(f.reads,[[{id:id(1),depth:2},{id:id(2),depth:2},{id:id(3),depth:1}]]);
  assert.deepEqual(await f.scan(),[]);
  assert.deepEqual(f.data,before);
});

test("a finished example with delivery, a waiting step and unrelated activity stay distinct",async()=>{
  const f=setup();
  Object.assign(f.task.properties,{status:"Закрыта",result:{reference:{blockId:id(40)}},
    source:{reference:{blockId:id(41)}},version:"1",closed:"2026-03-02"});
  f.project.content.push(text(41,note));
  f.task.content.push(text(40,note),text(42,"delivered "+link(41)));
  f.stage.properties.status="Ждём";
  f.project.properties.status="Ждём";
  for(const p of [f.project,f.stage])p.properties.tasks=rel(10,11);
  f.data[0].items.push(item(11,"Ждём",{project:rel(20),stage:rel(30),next:note}),
    item(12,"В работе",{started:"2026-03-01",assignee:rel(102)}));
  const before=structuredClone(f.data),result=await f.scan();
  has(result,10,"scope");
  has(result,11,"waiting");
  for(const n of [20,30]) {
    has(result,n,"no-active-task");
    has(result,n,"waiting");
    assert.ok(find(result,n).related.includes(id(10)));
  }
  assert.equal(find(result,12),undefined);
  assert.ok(!JSON.stringify(result).includes(note));
  assert.deepEqual(f.data,before);
});

test("a decision in a deferred or closed record surfaces for each affected job only once",async()=>{
  const f=setup();
  f.task.properties.status="Ждём";
  const decision=text(51,link(10)+" "+link(10)+" "+link(11)+" "+link(999));
  f.data[0].items.push(item(11,"Ждём"),item(12,"В плане",{},[decision]),
    item(13,"Закрыта",{},[text(52,link(10))]));
  f.project.content.push(text(53,link(11)));
  f.task.content.push(text(54,link(10)),{id:id(55),type:"code",markdown:link(11)});
  const rows=await f.scan();
  const first={card:id(12),block:id(51)};
  assert.deepEqual(find(rows,10).mentions,[first,{card:id(13),block:id(52)}]);
  assert.deepEqual(find(rows,11).mentions,[first,{card:id(20),block:id(53)}]);
  assert.ok(!JSON.stringify(rows).includes(id(999)));
});

test("reassigning work resolves the previous finding, a hold with active work still needs a decision",async()=>{
  const f=setup();
  f.project.properties.status="Ждём";
  f.task.properties.status="В плане";
  const stopped=await f.scan();
  has(stopped,10,"planned");
  has(stopped,20,"no-active-task");
  f.task.properties.status="Назначена";
  const changed=await f.scan();
  has(changed,20,"active-during-hold");
  has(changed,10,"start");
  assert.ok(!find(changed,20).signals.includes("no-active-task"));
  f.project.properties.status="В работе";
  f.task.properties.status="В работе";
  assert.deepEqual(await f.scan(),[]);
});

test("a later edit or active assignment must not hide a change recorded elsewhere",async()=>{
  const f=setup();
  f.task.metadata={lastModifiedAt:"2026-03-09T12:00:00Z"};
  const record=text(61,link(10));
  record.metadata={lastModifiedAt:"2026-03-08T11:00:00Z"};
  f.data[0].items.push(item(11,"Отменена",{},[record]));
  const rows=await f.scan();
  has(rows,10,"cross-reference");
  assert.deepEqual(find(rows,10).mentions,[{card:id(11),block:id(61)}]);
});

test("a link to the current result identifies its owning task in either read order",async()=>{
  for(const reversed of [false,true])for(const target of [10,41]) {
    const f=setup();
    f.task.properties.result={reference:{blockId:id(41)}};
    f.task.content.push(text(41,note));
    f.data[0].items.push(item(11,"В плане",{},[text(51,link(target))]));
    if(reversed)f.data[0].items.reverse();
    const rows=await f.scan();
    has(rows,10,"cross-reference");
    assert.deepEqual(find(rows,10).mentions,[{card:id(11),block:id(51)}]);
  }
});

test("a planned item without an assignee is visible by reference without replaying it",async()=>{
  for(const target of [11,41]) {
    const f=setup();
    f.data[0].items.push(item(11,"В плане",{result:{reference:{blockId:id(41)}}},[text(41,note)]));
    assert.deepEqual(await f.scan(),[]);
    f.project.content.push(text(52,link(target)));
    const rows=await f.scan();
    has(rows,11,"cross-reference");
    assert.deepEqual(find(rows,11).mentions,[{card:id(20),block:id(52)}]);
  }
});

test("links to a card and several of its paragraphs give one mention per source block",async()=>{
  const f=setup();
  f.task.content.push(text(41,note),text(42,link(41)));
  f.data[0].items.push(item(11,"Закрыта",{},[
    text(51,link(10)+" "+link(41)+" "+link(42)+" "+link(41)),text(52,link(42))
  ]));
  assert.deepEqual(find(await f.scan(),10).mentions,
    [{card:id(11),block:id(51)},{card:id(11),block:id(52)}]);
});

test("an unresolved external result cannot redirect a mention into the assigned task",async()=>{
  const f=setup();
  f.task.properties.result={reference:{blockId:id(404)}};
  f.project.content.push(text(51,link(404)));
  assert.deepEqual(await f.scan(),[]);
  f.task.content.push({id:id(404),type:"page",markdown:"result"});
  const rows=await f.scan();
  assert.deepEqual(find(rows,10).mentions,[{card:id(20),block:id(51)}]);
});

test("a busy stage cannot conceal a stalled sibling or a completed project with unresolved work",async()=>{
  const f=setup();
  f.data[2].items.push(item(31,"В работе",{project:rel(20),outcome:note}));
  f.project.properties.stages=rel(30,31);
  has(await f.scan(),31,"no-active-task");
  f.project.properties.status="Завершён";
  const rows=await f.scan();
  has(rows,20,"scope");has(rows,20,"open-work");
  f.stage.properties.status="Достигнут";
  has(await f.scan(),30,"open-work");
});

test("a closed standalone request from the delivery queue remains a scope check only",async()=>{
  const f=setup();
  f.data[0].items.push(item(11,"Закрыта"),item(12,"Отменена"),item(13,"Закрыта"));
  const requests=[11,11,12].map(n=>({card:id(n),attempt:()=>assert.fail("no dispatch")}));
  const rows=await f.scan({requests});
  assert.equal(rows.length,2);
  has(rows,11,"scope");has(rows,12,"scope");
  await assert.rejects(f.scan({requests:[{card:id(20)}]}));
});

test("one disputed reply surfaces all claimants including active work without contacting them",async()=>{
  const f=setup();
  f.data[0].items.push(item(11,"Закрыта"));
  const conflicts=[10,11].map(n=>({scope:"task",card:id(n)}));
  const requests=[{...conflicts[1],kind:"check",conflicts}];
  const result=await f.scan({requests});
  assert.equal(result.length,2);
  has(result,10,"scope");has(result,11,"scope");
  conflicts[0].card=id(98);
  await assert.rejects(f.scan({requests}),/incomplete/);
});
test("project replies stay in scope and inbox-only replies never become tasks",async()=>{
  const f=setup();
  const rows=await f.scan({requests:[{card:id(20),scope:"project"},{card:id(80),scope:"inbox"}]});
  assert.equal(rows.length,1);has(rows,20,"scope");
  for(const [card,scope] of [[20,"task"],[10,"project"],[30,"inbox"],[11,"project"],[20,"unknown"]]){
    await assert.rejects(f.scan({requests:[{card:id(card),scope}]}));
  }
});

test("business date, missing owner and missing start are independent observations",async()=>{
  const f=setup(),q={today:"2026-03-02"};
  Object.assign(f.task.properties,{started:"2026-02-31",owner:rel(),assignee:rel(1,2),due:q.today});
  f.project.properties.due="2026-03-03";
  const rows=await f.scan(q);
  for(const s of ["due","start","owner","assignee","links"])has(rows,10,s);
  assert.equal(find(rows,20),undefined);
  await assert.rejects(f.scan({today:"2026-02-31"}));
  f.task.properties.status="На проверке";
  has(await f.scan(),10,"reviewer");
});

test("missing reciprocals and a stage belonging to a different project need inspection",async()=>{
  for(const change of [
    f=>delete f.project.properties.tasks,
    f=>delete f.task.properties.project,
    f=>f.task.properties.stage=rel(300),
    f=>f.stage.properties.tasks=rel(10,10),
    f=>f.stage.properties.project=rel(21),
    f=>f.task.properties.stage={relations:null}
  ]) {
    const f=setup();change(f);
    assert.ok((await f.scan()).some(x=>x.signals.includes("links")));
  }
});

test("a malformed, incomplete or filtered read cannot report a clean board",async()=>{
  for(const change of [
    f=>f.data.pop(),f=>f.data.reverse(),f=>f.data[0].view=id(77),
    f=>delete f.task.content,f=>f.data[2].items.push(f.project),
    f=>f.task.content.push(text(40,note),text(40,note)),
    f=>f.task.content.push(text(20,note)),f=>f.task.content.push(text(1,note)),
    f=>f.task.content.push(text(99,null)),f=>f.project.id="missing"
  ]) {
    const f=setup();change(f);
    await assert.rejects(f.scan(),/incomplete progress review/);
  }
  assert.throws(()=>factory(setup().io,{...scope,stages:scope.board}),/incomplete/);
  const f=setup();f.task.properties.status="?";
  has(await f.scan(),10,"status");
});

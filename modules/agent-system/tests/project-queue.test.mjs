import {strict as assert} from "node:assert";
import {readFileSync} from "node:fs";
import {test} from "node:test";

const module=n=>Function("return "+readFileSync(new URL("../lib/"+n+".js",import.meta.url),"utf8"))();
const makePort=module("review-tools"),queue=module("project-queue");
const id=n=>"00000000-0000-0000-0000-"+String(n).padStart(12,"0");
const project=id(1),staff=id(2),card=id(4),source=id(7),employee=id(11);
const config={project,staff};
const eligible=()=>true;
const task={listStyle:"task",taskInfo:{state:"todo"}};
const custom=(n,markdown)=>({type:"text",id:id(n),markdown});
const assign=(n,p)=>({...custom(n,"- [ ] Check example · [Peer"+p+"](block://"+id(p)+")"),...task});
const person=n=>({type:"collectionItem",id:id(n),title:"Peer"+n,
  properties:{state:"Работает",availability:"Принимает задачи"},
  content:[custom(n+100,"[Написать в рабочий чат](https://chatgpt.com/local/"+id(n+20)+")")]});
function snapshot() {
  const stage={id:id(3),type:"page",...task,indentationLevel:1,markdown:"  - [ ] ### Step #этап"};
  const body=[custom(5,"[Step #этап](block://"+stage.id+")"),
    {...custom(6,"## Описание"),textStyle:"h2"},assign(7,11),
    {...custom(8,"## Заметки"),textStyle:"h2"}];
  const job={id:card,type:"page",...task,indentationLevel:2,markdown:"    - [ ] Work #задача",content:body};
  return structuredClone({root:{id:project,type:"page",content:[stage,job]},
    team:{id:staff,type:"collection",items:[person(11),person(12)]}});
}
function processFor(data,{response=()=>"accepted",onPrompt}={}) {
  const f={sent:[],starts:0};
  const io=makePort({
    mcp__codex_apps__craft_craft_read:async({command})=>{
      const all=[data.root,data.team,...data.root.content];
      return {content:command.split("; ").map(q=>{
        const page=all.find(t=>t.id===q.split(" ")[2]);
        return {type:"text",text:JSON.stringify({data:[page]})};
      })};
    },
    exec_command:async()=>{
      if(onPrompt)onPrompt();
      return {session_id:++f.starts,output:"Сообщение в рабочий чат: "};
    },
    write_stdin:async({chars})=>{
      if(chars==="\x03")return {output:"",exit_code:1};
      const body=JSON.parse(chars);f.sent.push(body);
      const r=response(body);
      return {output:r+"\n",exit_code:r==="accepted"?0:1};
    }
  },{repo:"/test/craft",space:id(60),profile:["/demo/client.conf","demo","/demo/bin/codex"],
    delay:async()=>assert.fail("a single pass must not sleep on a busy recipient")});
  return {pending:queue(io,config),io,f};
}
test("two independent restarts, no volatile input, and stop when work is complete",async()=>{
  const data=snapshot();
  for(const [signal,expected] of [["busy",{kind:"retry",detail:"busy",retryAfter:5}],
      ["disconnected 900",{kind:"retry",detail:"disconnected",retryAfter:900}],
      ["accepted",{kind:"submitted"}]]) {
    const {pending,f}=processFor(structuredClone(data),{response:()=>signal});
    const [item]=await pending();
    assert.equal(item.kind,"assigned");
    assert.deepEqual(await item.attempt(eligible),{kind:"preview"});
    assert.equal(f.starts,0);
    assert.deepEqual(await item.attempt(eligible,"attempt"),expected);
    assert.deepEqual(f.sent,[{thread:id(31),card,source,space:id(60),
      text:"Доставка поручений · Поручение по проекту"}]);
  }
  data.root.content[1].content[2].taskInfo={state:"done"};
  assert.deepEqual(await processFor(data).pending(),[]);
});
test("one busy destination leaves another free to start",async()=>{
  const data=snapshot();data.root.content[1].content.splice(3,0,assign(9,12));
  const {pending,f}=processFor(data,{response:r=>r.thread===id(31)?"busy":"accepted"});
  assert.deepEqual((await Promise.all((await pending()).map(i=>i.attempt(eligible,"attempt"))))
    .map(r=>r.kind),["retry","submitted"]);
  assert.equal(f.sent.length,2);
});
test("an unreadable task is reported without hiding a different assignment",async()=>{
  const data=snapshot(),j=data.root.content[1];
  data.root.content.splice(1,0,{...j,id:id(90),content:undefined});
  const [missing,other]=await processFor(data).pending();
  assert.deepEqual(missing,{kind:"check",card:id(90)});
  assert.equal(other.card,card);
  assert.deepEqual(await other.attempt(eligible),{kind:"preview"});
});
test("unconfirmed input remains recoverable through the source after a new pass",async()=>{
  const data=snapshot();
  const first=processFor(data,{response:()=>"unknown"});
  const [old]=await first.pending();
  assert.deepEqual(await old.attempt(eligible,"attempt"),{kind:"retry",detail:"unknown",retryAfter:5});
  const second=processFor(structuredClone(data)),[item]=await second.pending();
  assert.deepEqual(await item.attempt(eligible,"attempt"),{kind:"submitted"});
  assert.deepEqual(second.f.sent,first.f.sent);
});
test("later work, a changed address or scope, or a linked outcome withdraws the submission",async()=>{
  for(const edit of [
    (r,j,b)=>{r.content[0].taskInfo={state:"done"};},
    (r,j,b)=>{j.indentationLevel=1;},
    (r,j,b)=>{j.taskInfo={state:"done"};},
    (r,j,b)=>{b[2]=assign(7,12);},
    (r,j,b)=>{b[2].markdown=b[2].markdown.replace("Check","Revise");},
    (r,j,b)=>{b[2].taskInfo={state:"canceled"};},
    (r,j,b)=>{b.push(custom(18,"[Answer](block://"+source+")"));},
    (r,j,b,t)=>{t.items[0].content=person(14).content;},
    (r,j,b,t)=>{t.items[0].properties.state="Left";},
    (r,j,b)=>{b.splice(2,0,b.splice(3,1)[0]);}
  ]) {
    const data=snapshot(),j=data.root.content[1];
    const {pending,f}=processFor(data,{onPrompt:()=>edit(data.root,j,j.content,data.team)});
    const [r]=await pending();
    assert.deepEqual(await r.attempt(eligible,"attempt"),{kind:"changed"});
    assert.equal(f.starts,1);
    assert.equal(f.sent.length,0);
  }
});
test("no inferred assignments from the log, mentions, detached work or quoted text",async()=>{
  const data=snapshot(),b=data.root.content[1].content;
  b.push(assign(14,11));b[2].markdown+=" example";
  assert.deepEqual(await processFor(data).pending(),[]);
  for(const change of [
    d=>{d.root.content.shift();},
    d=>{d.root.content[1].content[0].markdown="Some stage";},
    d=>{d.root.content[1].content[2].markdown="> "+b[2].markdown;},
    d=>{d.root.content[1].markdown+=" /old";},
    d=>{d.root.content[0].markdown+="/готово";},
  ]) {
    const d=snapshot();change(d);
    assert.deepEqual(await processFor(d).pending(),[]);
  }
});
test("a possible result never causes another automatic delivery",async()=>{
  const data=snapshot();data.root.content[1].content.push(custom(17,"[Outcome](block://"+source+")"));
  const {pending,f}=processFor(data);
  const [{attempt,...entry}]=await pending();
  assert.deepEqual(entry,{kind:"check",employee,card,source,references:[id(17)]});
  assert.deepEqual(await attempt(eligible,"attempt"),{kind:"changed"});
  assert.deepEqual(await attempt(()=>({open:false,checked:[id(17)]}),"attempt"),{kind:"changed"});
  assert.equal(f.starts,0);
});
test("a missed delivery and an unrelated reference are not a permanent veto",async()=>{
  const data=snapshot(),body=data.root.content[1].content;
  body.push(custom(17,"[Not received](block://"+source+")"),custom(18,"[Mention](block://"+source+")"));
  const {pending,f}=processFor(data),[entry]=await pending();
  for(const checked of [[],[id(17)],[id(18),id(18)],[id(17),id(19)]]) {
    const result=await entry.attempt(()=>({open:true,checked}),"attempt");
    assert.deepEqual(result,{kind:"changed"});
  }
  assert.equal(f.starts,0);
  assert.deepEqual(await entry.attempt((job,person,point,refs)=>{
    assert.equal(job.id,card);assert.equal(person.id,employee);assert.equal(point,source);
    assert.deepEqual(refs,[id(17),id(18)]);
    return {open:true,checked:[id(18),id(17)]};
  },"attempt"),{kind:"submitted"});
  assert.equal(f.sent.length,1);
  assert.ok(!JSON.stringify(f.sent).includes("Not received"));
});
test("a reviewed reference that becomes a result during authorization cancels input",async()=>{
  const data=snapshot(),body=data.root.content[1].content;
  body.push(custom(17,"[Mention](block://"+source+")"));
  const {pending,f}=processFor(data,{onPrompt:()=>{
    body.at(-1).markdown="[Completed](block://"+source+")";
  }});
  const [entry]=await pending();
  assert.deepEqual(await entry.attempt(()=>({open:true,checked:[id(17)]}),"attempt"),{kind:"changed"});
  assert.equal(f.starts,1);assert.equal(f.sent.length,0);
});
test("no unlinked, unauthorized or forged submission",async()=>{
  const {pending,io,f}=processFor(snapshot(),{response:()=>"denied"});
  await assert.rejects(io.send({staff,employee,author:"A",text:"Ask"},eligible,"attempt"),/missing retry source/);
  const [item]=await pending();
  assert.deepEqual(await item.attempt(()=>false,"attempt"),{kind:"changed"});
  assert.equal(f.starts,0);
  item.employee=id(12);
  assert.deepEqual(await item.attempt(eligible,"attempt"),{kind:"stopped",detail:"denied"});
  assert.equal(f.sent.length,1);assert.equal(f.sent[0].thread,id(31));
});

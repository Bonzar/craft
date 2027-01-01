// Exercise both adapters together. All identifiers and observations are synthetic.
import {readFileSync} from "node:fs";
import assert from "node:assert/strict";
import {test} from "node:test";

const ref = name => readFileSync(new URL("../skill/references/" + name + ".md", import.meta.url), "utf8");
const guide = ref("coordination");
const roles = ref("roles-escalation");
const factory = name => Function("return " + readFileSync(new URL("../lib/" + name + ".js", import.meta.url),"utf8"))();
const bridge = factory("review-tools");
const review = factory("review");
const id = n => "00000000-0000-0000-0000-" + String(n).padStart(12,"0");
const relation = n => ({relations:[{blockId:id(n)}]});
const scope = {board:id(1),staff:id(2),self:id(3),active:id(4)};
const request = {task:id(5),reviewer:id(6),question:"Проверь сумму."};

test("the public guides use a single technical interface",()=>{
  assert.match(roles,/Координацию/);
  assert.match(roles,/риск для срока/);
  for(const text of [guide,roles,ref("company")]) {
    assert.doesNotMatch(text,/--outcome|busy yield|--pending-for|журнал[а]? доставки|служба продолжает доставку/i);
    assert.doesNotMatch(text,/Повтор уведомления|квитанц|подтверди приём|проверь получение|до получения ответа|не повторяй отправку/i);
  }
  assert.match(guide,/Код 0.*accepted.*старт хода/);
  assert.doesNotMatch(ref("company"),/busy|recorded|submitUserMessage|RRULE|--elapsed|thread_id/);
});

function fixture(signals, mutate=()=>{}) {
  const logs={reads:[], approvals:[], sent:[], delays:[], cancelled:0};
  const author="Автор", version="v1";
  const item={type:"collectionItem",id:id(5),title:"Пример",
    metadata:{lastModifiedAt:"2026-01-01T00:00:00Z"},
    properties:{owner:relation(3),assignee:relation(3),reviewer:relation(6),status:"На проверке",
      version,result:{title:version,reference:{blockId:id(7)}}},
    content:[{type:"text",id:id(7),markdown:"1 + 1 = 2"}]};
  const person=(n,title)=>({type:"collectionItem",id:id(n),title,
    properties:{state:"Работает",availability:"Принимает задачи"},
    content:[{markdown:"[Написать в рабочий чат](https://chatgpt.com/local/"+id(n+20)+")"}]});
  const team={type:"collection",id:id(2),items:[person(3,author),person(6,"Проверяющий")]};
  team.items[1].properties.reviews=relation(5);
  let elapsed=0;
  const tools={
    mcp__codex_apps__craft_craft_read({command}){
      logs.reads.push(command);
      if(logs.reads.length>20)throw Error("unexpected read");
      mutate(logs,item,team);
      const view=[{id:item.id,title:item.title,properties:item.properties}];
      return {content:[JSON.stringify({data:[item]}),JSON.stringify({data:[team]}),
        "Collection: Test <"+id(1)+">\nItems: 1\nFormat: markdown\n\n"+JSON.stringify(view)]
        .map(text=>({type:"text",text}))};
    },
    exec_command(o){
      logs.approvals.push(o);
      return {session_id:1,output:"Сообщение в рабочий чат: "};
    },
    write_stdin({session_id,chars}){
      assert.equal(session_id,1);
      if(chars==="\u0003"){logs.cancelled++;return {exit_code:130,output:""};}
      logs.sent.push(JSON.parse(chars));
      const signal=signals.shift();
      assert.ok(signal);
      return {exit_code:signal==="accepted"?0:1,output:signal+"\n"};
    }
  };
  const io=bridge(tools,{repo:"/test/craft",profile:["/example/client.conf","example-host","/example/bin/codex"],space:id(8),delay:s=>{logs.delays.push(s);elapsed+=s*1000;}});
  const run=async(mode="submit")=>{
    const realNow=Date.now;
    Date.now=()=>elapsed;
    try{return await review(io,scope)(request,mode);}
    finally{Date.now=realNow;}
  };
  return {run,logs};
}

test("temporary failures repeat only the question and the same two links",async()=>{
  const {run,logs}=fixture(["busy","disconnected","unknown","busy","busy","busy","accepted"]);
  assert.equal((await run()).kind,"submitted");
  assert.deepEqual(logs.delays,[5,10,20,40,60,60]);
  assert.equal(logs.sent.length,7);
  assert.equal(logs.approvals.length,7);
  assert.equal(logs.reads.length,14);
  for (const data of logs.sent) assert.deepEqual(data,{
    thread:id(26),card:id(5),source:id(7),space:id(8),text:"Автор · "+request.question});
  assert.ok(logs.approvals.every(c=>c.cmd==="python3 -IB modules/agent-system/lib/message.py /example/client.conf example-host /example/bin/codex"));
});

test("a version change while obtaining permission cancels the empty terminal",async()=>{
  const {run,logs}=fixture([], (log,item)=>{if(log.approvals.length)item.properties.version="v2";});
  assert.equal((await run()).kind,"changed");
  assert.equal(logs.cancelled,1);
  assert.equal(logs.sent.length,0);
});

test("a completed review during backoff or an explicit denial stops new sends",async()=>{
  const f=fixture(["busy"],(log,item)=>{if(log.sent.length)item.properties.review={reference:{blockId:id(9)}};});
  assert.equal((await f.run()).kind,"changed");
  assert.equal(f.logs.sent.length,1);
  const g=fixture(["denied"]);
  assert.deepEqual(await g.run(),{kind:"stopped",detail:"denied"});
  assert.equal(g.logs.sent.length,1);
  assert.equal(g.logs.delays.length,0);
});

test("retry minima do not alter the exponential schedule, the payload or the approval evidence",async()=>{
  const {run,logs}=fixture(["busy 35","disconnected 7","unknown 121","accepted"]);
  assert.equal((await run()).kind,"submitted");
  assert.deepEqual(logs.delays,[35,10,121]);
  assert.equal(logs.reads.length,8);
  assert.match(logs.approvals[1].justification,/35000.*35/);
  assert.match(logs.approvals[3].justification,/121000.*121/);
  assert.ok(logs.sent.every(data=>JSON.stringify(data)===JSON.stringify(logs.sent[0])));
});

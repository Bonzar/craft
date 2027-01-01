import {strict as assert} from "node:assert";
import {readFileSync} from "node:fs";
import {test} from "node:test";

const factory=Function("return "+readFileSync(new URL("../lib/review-tools.js",import.meta.url),"utf8"))();
const id=n=>"00000000-0000-0000-0000-"+n.toString(16).padStart(12,"0");
const task=id(1),board=id(2),reviewer=id(3),staff=id(4),source=id(5);
const question="Посмотри эту задачу и дай обратную связь.";
const route={target:id(10),card:task,source,owner:id(11),sender:id(12),
  revision:"2026-12-30T14:00:00.152Z",repeat:false};
const snapshot="1."+"d".repeat(64);
const addr="Адреса и параметры: ",line="Сообщение коллеге без ссылок: ";
const session=output=>({session_id:23,output});
const end=(s,exit_code=0)=>({output:"\r\n"+s+"\r\nConnection to host closed.\r\n",exit_code});
const text=s=>({content:[{type:"text",text:s}]});
const block=(n,more={})=>({id:id(n),type:"collectionItem",...more});
const row=(b,nextCursor)=>JSON.stringify({data:[b],nextCursor});
const reads=[{id:task,depth:-1,metadata:true},{id:staff,depth:2},{id:board,depth:1,metadata:true}];

function setup() {
  const f={read:[],save:[],shell:[],stdin:[],r:[],s:[],wait:[]};
  function take(q){
    if(!q.length)throw Error("unexpected tool call");
    const answer=q.shift();
    if(answer instanceof Error)throw answer;
    return answer;
  }
  f.port=factory({
    mcp__codex_apps__craft_craft_read(arg){f.read.push(arg.command);return take(f.r);},
    mcp__codex_apps__craft_craft_write(arg){f.save.push(arg.command);throw Error("unexpected mutation");},
    exec_command(arg){f.shell.push(arg);return take(f.s);},
    write_stdin(arg){f.stdin.push(arg);return take(f.s);}
  },{repo:"/test/craft",delay:async n=>f.wait.push(n)});
  return f;
}

test("native batches, complete child list and a private, typed result",async()=>{
  const f=setup(),job=block(1,{content:[block(6)]}),team=block(4),index=block(2);
  f.r=[text([row(job,"50:tail"),row(team),row(index)].join("\n\n")),
    text(row({...job,content:[block(7)]}))];
  const result=await f.port.read(reads);
  assert.deepEqual(result,[{...job,content:[block(6),block(7)]},team,index]);
  assert.equal(f.read.length,2);
  assert.deepEqual(f.read[0].split("; "),[
    "blocks get "+task+" --depth -1 --format json --fetchMetadata",
    "blocks get "+staff+" --depth 2 --format json",
    "blocks get "+board+" --depth 1 --format json --fetchMetadata"]);
  assert.ok(f.read[1].includes("--cursor 50:tail"));
  assert.equal(f.save.length+f.shell.length,0);
});

test("detect missing, mixed or repeating pages and never interpolate a token",async()=>{
  const b=block(1,{content:[block(7)]});
  for(const pages of [[text(row(block(3)))],[text("not JSON")],
    [text(row(b,"50:tail")),text(row(b,"50:tail"))],
    [text(row(b,"50:tail")),text(row(b))],
    [text(row(b,"50:tail")),text(row({...b,title:"different",content:[block(8)]}))],
    [text(row(b,"x; blocks add"))],[text(JSON.stringify({data:[b,b]}))]]){
    const f=setup(); f.r=pages;
    await assert.rejects(()=>f.port.read([reads[0]]));
    assert.equal(f.read.join("").includes("blocks add"),false);
    assert.equal(f.shell.length+f.save.length,0);
  }
});

test("read throttling backs off, an explicit refusal is final",async()=>{
  const f=setup();
  f.r=[{...text("429 Retry after 12 seconds"),isError:true},text(row(block(1)))];
  assert.deepEqual(await f.port.read([reads[0]]),[block(1)]);
  assert.deepEqual(f.wait,[12]);
  const h=setup();
  h.r=[{...text("McpServerError: Connection failed."),isError:true},
    {...text("McpServerError: Craft space request limit exceeded. The 100-request budget is shared across links and MCP connections. Retry after 13 seconds."),isError:true},
    text(row(block(1)))];
  await h.port.read([reads[0]]);
  assert.deepEqual(h.wait,[5,13]);
  assert.equal(h.save.length,0);
  const g=setup();
  g.r=[{...text("403 Forbidden"),isError:true}];
  await assert.rejects(()=>g.port.read([reads[0]]));
  assert.deepEqual(g.wait,[]);
  assert.equal(g.read.length,1);
});

test("malformed addresses and content cannot reach either tool",async()=>{
  const f=setup();
  await assert.rejects(()=>f.port.read([{id:task,depth:"1; bad"}]));
  for(const bad of [{...route,target:"--help"},{...route,owner:route.target},
    {...route,sender:route.target},{...route,revision:"now --repeat"}])
    await assert.rejects(()=>f.port.status(bad));
  for(const bad of [{snapshot:"0.bad",question},{snapshot,question:"a\nb"},{snapshot,question:"/help"}])
    await assert.rejects(()=>f.port.write({...route,...bad}));
  assert.equal(f.shell.length+f.save.length+f.read.length,0);
});

test("only the approved executable sees the route and receives a plain message after the two prompts",async()=>{
  const f=setup(),r={...route,repeat:true};
  f.s=[session("Адреса и "),session("параметры: "),end("ready "+snapshot),
    session(addr),session("\r\n"+line),session(""),end("deliver"),session(addr),end("accepted")];
  assert.deepEqual(await f.port.status(r),{kind:"ready",snapshot});
  assert.deepEqual(await f.port.write({...r,question,snapshot}),{kind:"deliver"});
  assert.equal(f.shell.length,3);
  for(const [i,req] of f.shell.entries()){
    assert.equal(req.workdir,"/test/craft");
    assert.equal(req.sandbox_permissions,"require_escalated");
    assert.equal(req.tty,true);
    assert.equal(req.cmd,"ssh -tt -F ../.craft-ssh/config craft-vm '~/.local/bin/company-handover "+(i===1?"write":"status")+"'");
    assert.ok(req.justification.includes(task)&&req.justification.includes(source));
    assert.ok(req.justification.includes(route.target)&&req.justification.includes(route.sender));
    assert.ok(req.justification.includes("На проверке"));
    if (i<2) assert.ok(req.justification.includes("повтор"));
    assert.ok(!req.cmd.includes(question));
  }
  const keys=[route.target,task,source,"--review --owner",route.owner,"--revision",route.revision,
    "--sender",route.sender,"--repeat"].join(" ");
  assert.deepEqual(f.stdin.map(x=>x.chars),["",keys+"\n",keys+" --snapshot "+snapshot+"\n",question+"\n","",[route.target,task,source,"--outcome"].join(" ")+"\n"]);
  assert.ok(f.stdin.every(x=>x.session_id===23));
});

test("only a specific outcome, not a discussion or chat history",async()=>{
  const f=setup();f.s=[session(addr),end("accepted")];
  assert.deepEqual(await f.port.outcome(route),{kind:"accepted"});
  assert.equal(f.stdin[0].chars,[route.target,task,source,"--outcome"].join(" ")+"\n");
  assert.ok(f.shell[0].cmd.endsWith(" status'"));
});

test("no question after an early stop and no equivocal success",async()=>{
  for(const [output,expected] of [["paused","paused"],["unavailable","unavailable"],
    ["recorded","recorded"],["busy","busy"],["busy yield","busy yield"],["deliver","invalid"],
    ["paused\ndeliver","invalid"],["unexpected","invalid"]]){
    const f=setup();f.s=[session(addr),end(output)];
    assert.equal((await f.port.write({...route,question,snapshot})).kind,expected);
    assert.equal(f.stdin.length,1);
  }
  for(const [output,code,expected] of [["busy yield",0,"busy yield"],
    ["Неясно, дошло ли сообщение. Повтори.",1,"uncertain"],
    ["Рабочий чат начал обрабатывать сообщение. Результат неизвестен.",1,"started"],
    ["Не удалось проверить связь. Сверь карточку и доступ.",1,"stopped"],
    ["deliver",1,"invalid"],["deliver\nunavailable",0,"invalid"]]){
    const f=setup();f.s=[session(addr),session(line),end(output,code)];
    assert.equal((await f.port.write({...route,question,snapshot})).kind,expected);
    assert.equal(f.stdin.length,2);
  }
});

test("approval distinguishes the failed action, journal result and risk of duplicate input",async()=>{
  for(const journal of ["uncertain","accepted"]) {
    const f=setup(),retry={...route,repeat:true};
    const facts={attempt:"uncertain",journal};
    f.s=[session(addr),end("ready "+snapshot),session(addr),session(line),end("busy")];
    await f.port.status(retry,facts);
    await f.port.write({...retry,snapshot,question},facts);
    assert.equal(f.shell.length,2);
    for (const req of f.shell) {
      assert.equal(req.sandbox_permissions,"require_escalated");
      assert.ok(req.justification.includes("исход uncertain"));
      assert.ok(req.justification.includes("журнал "+journal));
      assert.ok(req.justification.includes("повтор"));
      if (journal==="accepted") assert.ok(req.justification.includes("без привязки к версии"));
    }
    assert.match(f.shell[0].justification,/без открытия чата и отправки/);
    assert.match(f.shell[1].justification,/дубликат/);
    assert.match(f.shell[1].justification,/одно заключение/);
    assert.match(f.shell[1].justification,/сверены/);
    assert.ok(!f.stdin.some(t=>t.chars.includes(journal)));
  }
});

test("no unsupported approval claims, refusal or raw error text becomes a retry",async()=>{
  for (const extra of [{attempt:"busy",journal:"denied"},{attempt:"denied",journal:"ready"},
    {attempt:"arbitrary text",journal:"recorded"},{attempt:{},journal:"ready"}]) {
    const f=setup();
    await assert.rejects(()=>f.port.write({...route,repeat:true,question,snapshot},extra));
    assert.equal(f.shell.length,0);
  }
});

test("a new client checks the earlier outcome before starting the same review again",async()=>{
  for(const previous of ["ready","uncertain","unknown","not_sent","accepted","started","denied","paused"]) {
    const f=setup();
    f.s=[session(addr),end("ready "+snapshot),session(addr),end(previous)];
    const out=await f.port.status(route);
    assert.equal(out.kind,previous==="accepted"?"unknown":previous);
    if (previous!=="ready") assert.equal(out.snapshot,undefined);
    if(previous==="ready") assert.equal(out.snapshot,snapshot);
    assert.equal(f.shell.length,2);
    assert.ok(f.shell.every(x=>x.cmd.endsWith("status'")));
    assert.ok(f.stdin[1].chars.endsWith("--outcome\n"));
  }
});

test("the measured wait is for approval only, never part of the user's message",async()=>{
  const f=setup();
  f.s=[session(addr),session(line),end("busy")];
  const metadata={attempt:"uncertain",journal:"uncertain",required:5,elapsed:5021};
  const pending={...route,repeat:true,question,snapshot};
  assert.equal((await f.port.write(pending,metadata)).kind,"busy");
  assert.match(f.shell[0].justification,/5021 мс при минимуме 5 с/);
  assert.equal(f.stdin[1].chars,question+"\n");
  assert.ok(f.stdin.every(s=>!s.chars.includes("5021")));
  for(const elapsed of [-1,4999,undefined,"5000",Infinity]) {
    const g=setup();
    await assert.rejects(()=>g.port.write(pending,{...metadata,elapsed}),/short delay/);
    assert.equal(g.shell.length,0);
  }
});

test("a silent close is retryable only after the journal read reached the prompt",async()=>{
  for (const [steps,kind] of [
    [[end("",255)],"invalid"],
    [[session(addr),end("",255)],"disconnected"],
    [[session(addr),end("Connection reset by host",255)],"disconnected"],
    [[session(addr),end("Permission denied (publickey).",255)],"denied"],
    [[session(addr),end("unrecognized diagnostic",255)],"invalid"]
  ]) {
    const f=setup(); f.s=steps;
    assert.equal((await f.port.outcome(route)).kind,kind);
    assert.ok(f.shell.every(r=>r.cmd.endsWith("status'")));
  }
  const f=setup();f.s=[session(addr),end("",255)];
  assert.equal((await f.port.write({...route,question,snapshot})).kind,"invalid");
});

test("a recovered journal and version appear only in the local approval details",async()=>{
  const f=setup();
  f.s=[session(addr),session(line),end("busy")];
  const metadata={attempt:"started",journal:"started",required:10,elapsed:10012,
    readFailures:1,readWait:20007};
  const work={...route,repeat:true,version:"Чертёж 4",question,snapshot};
  assert.equal((await f.port.write(work,metadata)).kind,"busy");
  const explanation=f.shell[0].justification;
  assert.ok(explanation.includes("Чертёж 4"));
  assert.match(explanation,/started, журнал started/);
  assert.match(explanation,/10012 мс при минимуме 10 с/);
  assert.match(explanation,/Обрывов чтения журнала 1.*20007 мс/);
  assert.ok(f.stdin.every(s=>!/(Чертёж|10012|20007|started)/.test(s.chars)));
  assert.equal(f.stdin[1].chars,question+"\n");
  for(const bad of [{readFailures:0},{readWait:0},{readWait:-1},{readFailures:"2"}]) {
    const g=setup();
    await assert.rejects(()=>g.port.write(work,{...metadata,...bad}),/invalid read retry/);
    assert.equal(g.shell.length,0);
  }
  const g=setup();
  await assert.rejects(()=>g.port.write({...work,version:"a\nb"},metadata),/invalid text/);
  assert.equal(g.shell.length,0);
});

test("automatic review refusal is surfaced, no second attempt or alternative command",async()=>{
  for(const steps of [[],[session(addr)],[session(addr),session(line)]]){
    const f=setup();f.s=[...steps,new Error("auto review denied")];
    await assert.rejects(()=>f.port.write({...route,question,snapshot}),/auto review denied/);
    assert.equal(f.shell.length,1);
    assert.equal(f.stdin.length,steps.length);
  }
});

test("losing the read after deliver preserves the success signal and counts the first failure",async()=>{
  const f=setup(),work={...route,question,snapshot};
  f.s=[session(addr),session(line),end("deliver"),session(addr),end("",255)];
  assert.deepEqual(await f.port.write(work),{kind:"disconnected",afterDeliver:true});
  f.s=[session(addr),session(line),end("busy")];
  const facts={attempt:"deliver",journal:"accepted",required:5,elapsed:5021,
    readFailures:2,readWait:10019};
  assert.equal((await f.port.write({...work,repeat:true},facts)).kind,"busy");
  const reason=f.shell.at(-1).justification;
  assert.match(reason,/deliver.*accepted.*без привязки/);
  assert.match(reason,/первое чтение/i);
  assert.match(reason,/5021 мс.*Обрывов чтения журнала 2.*10019 мс/);
  assert.ok(f.stdin.every(t=>!t.chars.includes("deliver")));
  for(const bad of [undefined,0,-1]) {
    const g=setup();
    await assert.rejects(()=>g.port.write({...work,repeat:true},{...facts,readFailures:bad}));
    assert.equal(g.shell.length,0);
  }
});

test("a zero CLI exit on a previous release does not prove admission",async()=>{
  for(const signal of ["success","ready","started","unknown","uncertain","accepted","denied"]){
    const f=setup();f.s=[session(addr),session(line),end("deliver"),session(addr),end(signal)];
    const reply=await f.port.write({...route,question,snapshot});
    assert.equal(reply.kind,signal==="accepted"?"deliver":signal==="denied"?"denied":
      ["success","ready"].includes(signal)?"uncertain":signal);
    assert.equal(f.shell.length,2);
    assert.ok(f.shell[1].cmd.endsWith(" status'"));
    assert.equal(f.stdin.at(-1).chars,[route.target,task,source,"--outcome"].join(" ")+"\n");
  }
});

test("the active view returns typed rows, without loading closed work",async()=>{
  const f=setup(),active=id(88),rows=[{id:task,title:"Пример",properties:{status:"В работе"}}];
  const q=[reads[0],reads[1],{...reads[2],view:active}];
  const head="Collection: Задачи <"+board+">\nItems: 1\nFormat: markdown\n\n";
  const input=rows=>text([row(block(1)),row(block(4)),head+JSON.stringify(rows,null,2)].join("\n\n"));
  f.r=[input(rows)];
  const [,,index]=await f.port.read(q);
  assert.deepEqual(index,{id:board,type:"collection",view:active,
    items:[{...rows[0],type:"collectionItem"}]});
  assert.equal(f.read.length,1);
  assert.ok(f.read[0].endsWith("collections items-get --collection "+board+" --view "+active+" --depth 0 --format markdown"));
  assert.equal(f.read[0].includes("blocks get "+board),false);
  for(const response of [input([]),input([...rows,...rows]),input([{...rows[0],id:"invalid"}]),
      input(rows.slice(0,0)),text(input(rows).content[0].text.replace(board,id(22))),
      text(input(rows).content[0].text+"\nNext page: 50:tail")]){
    const g=setup(); g.r=[response];
    await assert.rejects(()=>g.port.read(q));
    assert.equal(g.save.length+g.shell.length,0);
  }
});

test("a transport exit can be retried but a refusal or an unknown error cannot",async()=>{
  for(const [failure,kind] of [["Connection to host closed by remote host.","disconnected"],
    ["","disconnected"],["client_loop: send disconnect: Broken pipe","disconnected"],
    ["Permission denied (publickey).","denied"],["Host key verification failed.","invalid"],
    ["broken command","invalid"]]) {
    const f=setup();
    f.s=[session(addr),session(line),end(failure,255)];
    assert.equal((await f.port.write({...route,question,snapshot})).kind,kind);
    assert.equal(f.stdin.length,2);
  }
});

test("only the bound recorded-only action can reconcile a return without posting",async()=>{
  for (const signal of ["recorded","paused","busy","unavailable","deliver"]) {
    const f=setup();
    f.s=[session(addr),end(signal)];
    const r=await f.port.observe({...route,snapshot});
    assert.equal(r.kind,signal==="deliver"?"invalid":signal);
    assert.equal(f.shell.length,1);
    assert.ok(f.shell[0].cmd.endsWith(" write'"));
    assert.match(f.shell[0].justification,/без отправки/);
    assert.deepEqual(f.stdin.map(m=>m.chars),[[route.target,task,source,"--review",
      "--owner",route.owner,"--revision",route.revision,"--sender",route.sender,
      "--recorded-only","--snapshot",snapshot].join(" ")+"\n"]);
  }
  const g=setup();
  for(const props of [{repeat:true},{snapshot:"x"},{question}])
    await assert.rejects(()=>g.port.observe({...route,snapshot,...props}));
  assert.equal(g.shell.length,0);
  const h=setup();
  h.s=[session(addr),session(line),end("aborted",1)];
  assert.equal((await h.port.observe({...route,snapshot})).kind,"invalid");
  assert.equal(h.stdin.at(-1).chars,"\u0003");
});

test("the bridge for a published result has no Craft editing operation",async()=>{
  const f=setup();
  assert.equal("save" in f.port,false);
});

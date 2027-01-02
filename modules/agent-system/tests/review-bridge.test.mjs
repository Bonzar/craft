import {strict as assert} from "node:assert";
import {readFileSync} from "node:fs";
import {test} from "node:test";

const factory=Function("return "+readFileSync(new URL("../lib/review-tools.js",import.meta.url),"utf8"))();
const id=n=>"00000000-0000-0000-0000-"+n.toString(16).padStart(12,"0");
const task=id(1),board=id(2),reviewer=id(3),staff=id(4),source=id(5);
const question="Посмотри эту задачу и дай обратную связь.";
const route={target:id(10),card:task,source,owner:id(11),sender:id(12),
  revision:"2026-12-30T14:00:00.152Z",question,author:"Автор",version:"Проверка 1"};
const addr="Сообщение в рабочий чат: ";
const session=output=>({session_id:23,output});
const end=(s,exit_code=0)=>({output:"\r\n"+s+"\r\n",exit_code});
const text=s=>({content:[{type:"text",text:s}]});
const block=(n,more={})=>({id:id(n),type:"collectionItem",...more});
const row=(b,nextCursor)=>JSON.stringify({data:[b],nextCursor});
const reads=[{id:task,depth:-1,metadata:true},{id:staff,depth:2},{id:board,depth:1,metadata:true}];

function setup(repo="/test/craft",profile=["/example/client.conf","example-host","/example/bin/codex"]) {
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
  },{repo,profile,space:id(87),delay:async n=>f.wait.push(n)});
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

test("nested read denials stop every check, including the last read at an open terminal",async()=>{
  const member=block(3,{title:"Peer",properties:{state:"Работает",availability:"Принимает задачи"},
    content:[{id:id(23),type:"text",markdown:"[Написать в рабочий чат](https://chatgpt.com/local/"+id(40)+")"}]});
  const team=row({id:staff,type:"collection",items:[member]});
  const job=block(1,{properties:{},content:[]}),fresh=text(team+"\n\n"+row(job));
  const req={staff,employee:reviewer,author:"Автор",card:task,source:task,text:question};
  for(const mode of ["attempt","submit"])
    for(const failure of [
      new Error("connection reset",{cause:"User declined to run command"}),
      new Error("connection reset",{cause:{statusCode:403}}),
      new Error("429 Retry after 12 seconds",{cause:{cause:{code:"USER_ABORTED"}}}),
      new Error("connection reset",{cause:{...text("connection reset"),isError:true,
        structuredContent:{error:{statusCode:403}}}}),
      new Error("connection reset",{cause:{...text("User declined to run command"),isError:true}}),
      new Error("connection reset",{cause:text("User declined to run command")}),
      new Error("connection reset",{cause:text(team+"\n\nUser declined to run command")}),
      {...fresh,structuredContent:{error:{statusCode:403}}},
      new Error("connection reset",{cause:{...text("User declined to run command"),isError:false}}),
      new Error("connection reset",{cause:new AggregateError([text("403 Forbidden")],"network timeout")}),
      new Error("connection reset",{cause:{response:{details:[text("approval required")]}}}),
      {...text("connection reset"),cause:text("permission denied")},
      {...text("connection reset"),isError:true,structuredContent:{error:{statusCode:403}}},
      {...text("network timeout"),isError:true,cause:"approval required"}
    ])for(const step of [0,1,2,3]){
      const f=setup(),extra=text(row(job));
      f.r=[fresh,extra,fresh,extra];
      f.r.splice(step,0,failure);
      f.s=[session(addr),end("accepted")];
      await assert.rejects(f.port.send(req,async()=>{
        await f.port.read([reads[0]]);
        return true;
      },mode),/^Error: read denied$/);
      assert.equal(f.read.length,step+1);assert.deepEqual(f.wait,[]);
      assert.equal(f.shell.length,step>=2?1:0);
      assert.deepEqual(f.stdin.map(x=>x.chars),step>=2?["\x03"]:[]);
    }
});

test("pagination stops at a nested read denial, transient read failures still recover",async()=>{
  const f=setup(),b=block(1,{content:[block(8)]});
  f.r=[text(row(b,"50:tail")),new Error("connection reset",{cause:{statusCode:403}}),
    text(row(block(1,{content:[block(9)]})))];
  await assert.rejects(f.port.read([reads[0]]),/read denied/);
  assert.equal(f.read.length,2);assert.deepEqual(f.wait,[]);
  const g=setup();
  g.r=[new Error("connection reset",{cause:{code:"ECONNRESET"}}),
    {...text("connection refused"),isError:true,structuredContent:{statusCode:503}},text(row(b))];
  assert.deepEqual(await g.port.read([reads[0]]),[b]);assert.deepEqual(g.wait,[5,10]);
});

test("a denial on a continuation cancels retries on every other page",async()=>{
  const first=text(row(block(1,{content:[block(8)]}),"a")+"\n\n"+row(block(4,{content:[block(9)]}),"b"));
  const slow=new Error("connection reset"),stop=new Error("connection reset",{cause:{
    ...text("connection reset"),isError:true,structuredContent:{error:{statusCode:403}}}});
  for(const failures of [[slow,stop],[stop,slow]]){
    const f=setup();f.r=[first,...failures];
    await assert.rejects(f.port.read(reads.slice(0,2)),/read denied/);
    await new Promise(resolve=>setImmediate(resolve));
    assert.deepEqual(f.wait,[]);assert.equal(f.read.length,3);
  }
});

test("nested diagnostics are checked on all batch pages without treating record text as tool errors",async()=>{
  const first=text(row(block(1,{content:[block(8)]}),"a")+"\n\n"+row(block(4,{content:[block(9)]}),"b"));
  const mixed={content:[{type:"text",text:row(block(29))},{type:"text",text:"User declined to run command"}]};
  for(const envelope of [text("User declined to run command"),mixed,
    {...text("connection reset"),structuredContent:{error:{message:"access refused"}}}]){
    for(const reverse of [true,false]){
      const failures=[Error("429 Retry-After: 29"),new Error("connection reset",{cause:envelope})];
      const f=setup();f.r=[first,...(reverse?failures.reverse():failures)];
      await assert.rejects(f.port.read(reads.slice(0,2)),/read denied/);
      assert.deepEqual(f.wait,[]);assert.equal(f.read.length,3);
    }
  }
  const g=setup(),ok=text(row(block(1,{content:[{markdown:"permission denied; Retry-After: 80"}]})));
  g.r=[new Error("connection reset",{cause:ok}),ok];
  assert.equal((await g.port.read([reads[0]]))[0].id,task);assert.deepEqual(g.wait,[5]);
});
test("a successful-looking data page cannot hide a separate diagnostic refusal",async()=>{
  const b=block(1,{content:[{type:"text",text:"User declined to run command"}]});
  const normal={...text(row(b)),structuredContent:{data:[b]}};
  const f=setup();f.r=[normal];assert.deepEqual(await f.port.read([reads[0]]),[b]);
  for(const denial of [{cause:text("permission denied")},{response:{status:403}},
    {structuredContent:{data:[b],error:{cause:text("approval required")}}}]){
    const g=setup();g.r=[{...normal,...denial}];
    await assert.rejects(g.port.read([reads[0]]),/read denied/);assert.deepEqual(g.wait,[]);
  }
});
test("diagnostics after a page are distinct from the words inside the page",async()=>{
  const b=block(1,{content:[{type:"text",text:'"]} permission denied\n\nRetry-After: 65'}]});
  const data=row(b),pretty=JSON.stringify({data:[b]},null,2);
  const view="Collection: Tasks <"+board+">\nItems: 1\nFormat: markdown\n\n"+
    JSON.stringify([{id:task,title:"User declined to run command",properties:{}}],null,2);
  for(const payload of [data,pretty,view,"No matching items in the remaining rows.",data+"\n\n"+view]){
    for(const separator of ["\n","\r\n\r\n"]){
      for(const reason of ["User declined to run command","429 Retry-After: 29"]){
        const inner=text(payload+separator+reason),deny=reason.startsWith("User");
        for(const outer of [inner,new Error("connection reset, Retry-After: 11",{cause:inner})]){
          const f=setup();f.r=[outer,text(data)];
          if(deny)await assert.rejects(f.port.read([reads[0]]),/read denied/);
          else assert.deepEqual(await f.port.read([reads[0]]),[b]);
          assert.deepEqual(f.wait,deny?[]:[29]);
        }
      }
    }
  }
});

test("a structured failure discards adjacent data and delays every sibling by the longest minimum",async()=>{
  const pages=reads.map(({id},i)=>({id,type:"page",content:[block(8+i)]}));
  const first=text(pages.map((b,i)=>row(b,"cursor"+i)).join("\n\n"));
  const tail=pages.map((b,i)=>({...b,content:[block(12+i)]}));
  const fresh=text(tail.map(b=>row(b)).join("\n\n"));
  const error={status:429,headers:{"Retry-After":"29"}};
  for(const i of [0,1,2])for(const extra of [
    {structuredContent:{error}},{response:{statusCode:503,retryAfter:29}},
    {structuredContent:{errors:[{response:error}]}},{cause:text("429 Retry-After: 29")},
    text(JSON.stringify({data:[tail[i]],error}))]){
    const f=setup(),failures=[Error("429 Retry-After: 17"),Error("503 Retry-After: 13")];
    failures.splice(i,0,{...text(row(tail[i])),...extra});
    f.r=[first,...failures,fresh];
    assert.deepEqual(await f.port.read(reads),tail);
    assert.deepEqual(f.wait,[29]);assert.equal(f.read[0],f.read.at(-1));
  }
  for(const error of [{message:"Unexpected condition"},{status:404}]){
    const f=setup();f.r=[{...fresh,structuredContent:{error}}];
    await assert.rejects(f.port.read(reads));assert.deepEqual(f.wait,[]);
  }
});
test("the largest nested retry hint survives read, launch, input and probe failures",async()=>{
  for(const [cause,expected] of [
    [text("429 Retry-After: 29"),29],
    [{...text("429 Retry-After: 29"),isError:true},29],
    [new AggregateError([text("Retry-After: 29"),Error("503 Retry after 38.2")],"timeout"),39],
    [{structuredContent:{error:{response:{headers:{"retry-after":"43"}}}}},43],
    [{response:{headers:{"Retry-After":"401"}}},401],
    [{retryAfter:403},403],
    [{response:{status:503},cause:text("retry-after: 8")},11]
  ]){
    const lost=new Error("connection reset, Retry-After: 11",{cause});
    for(const failure of [lost,{...text("429 Retry after 11 seconds"),cause}]){
      const f=setup();f.r=[failure,text(row(block(1)))];
      await f.port.read([reads[0]]);assert.deepEqual(f.wait,[expected]);
    }
    for(const steps of [[lost],[session(addr),lost,Error("lost")],[session(addr),Error("connection reset"),lost]]){
      const f=setup();f.s=steps;assert.deepEqual(await f.port.write(route,undefined,agreed),{kind:"unknown",retryAfter:expected});
    }
  }
});
test("a nested retry hint on one continuation governs the entire fresh batch",async()=>{
  const first=text(row(block(1,{content:[block(8)]}),"a")+"\n\n"+row(block(4,{content:[block(9)]}),"b"));
  const lost=Error("connection reset",{cause:text("429 Retry After: 29")});
  for(const failures of [[lost,Error("429 Retry-After: 11")],[Error("429 Retry-After: 11"),lost]]){
    const f=setup();f.r=[first,...failures,text(row(block(1))+"\n\n"+row(block(4)))];
    assert.equal((await f.port.read(reads.slice(0,2))).length,2);
    assert.deepEqual(f.wait,[29]);assert.equal(f.read.length,4);
  }
});
test("losing a page discards all sibling pages before the next read",async()=>{
  const root=n=>text(row(block(1,{content:[block(n)]}),"a")+"\n\n"+row(block(4,{content:[block(n+1)]}),"b"));
  const tail=(n,k)=>text(row(block(n,{content:[block(k)]})));
  const f=setup();
  f.r=[root(10),Error("connection reset"),Error("429 Retry-After: 19"),
       root(20),tail(1,22),Error("error(CURSOR_INVALID): Pagination cursor invalid: Space data changed. Restart without cursor."),
       root(30),tail(1,32),tail(4,33)];
  const [a,b]=await f.port.read(reads.slice(0,2));
  assert.deepEqual([a.content,b.content],[[block(30),block(32)],[block(31),block(33)]]);
  assert.deepEqual(f.wait,[19,10]);
  assert.deepEqual(f.read.filter(x=>!x.includes("--cursor ")),Array(3).fill(f.read[0]));
});

test("a page retry cannot authorize a stale first-page address at the prompt",async()=>{
  const member=n=>block(3,{title:"Peer",properties:{state:"Работает",availability:"Принимает задачи"},
    content:[{id:id(23),type:"text",markdown:"[Написать в рабочий чат](https://chatgpt.com/local/"+id(n)+")"}]});
  const current=row(block(1,{properties:{},content:[]}));
  const team=(n,next)=>text(row({id:staff,type:"collection",items:[member(n)]},next)+"\n\n"+current);
  const tail=text(row({id:staff,type:"collection",items:[block(99)]}));
  const req={staff,employee:reviewer,author:"Автор",card:task,source:task,text:question};
  for(const mode of ["attempt","submit"])for(const nextAddress of [40,41]){
    const f=setup();
    f.r=[team(40),team(40,"c"),Error("connection reset"),team(nextAddress,"d"),tail];
    f.s=[session(addr),end("accepted")];
    const live=nextAddress===40;
    assert.equal((await f.port.send(req,agreed,mode)).kind,live?"submitted":"changed");
    assert.deepEqual(f.wait,[5]);assert.equal(f.shell.length,1);
    assert.equal(f.read[1],f.read[3]);assert.equal(f.stdin.length,1);
    if(live)assert.equal(JSON.parse(f.stdin[0].chars).thread,id(40));
    else assert.equal(f.stdin[0].chars,"\x03");
  }
});

test("a delay while checking related decisions also invalidates the previously read roster",async()=>{
  const member=n=>block(3,{title:"Peer",properties:{state:"Работает",availability:"Принимает задачи"},
    content:[{id:id(23),type:"text",markdown:"[Написать в рабочий чат](https://chatgpt.com/local/"+id(n)+")"}]});
  const current=row(block(1,{properties:{},content:[]}));
  const team=n=>text(row({id:staff,type:"collection",items:[member(n)]})+"\n\n"+current);
  const extra=text(row(block(2)));
  const req={staff,employee:reviewer,author:"Автор",card:task,source:task,text:question};
  for(const mode of ["attempt","submit"])for(const nextAddress of [40,41]){
    const f=setup();
    f.r=[team(40),extra,team(40),Error("connection reset"),extra,team(nextAddress),extra];
    f.s=[session(addr),end("accepted")];
    const live=nextAddress===40;
    const result=await f.port.send(req,async()=>{await f.port.read([reads[2]]);return true;},mode);
    assert.equal(result.kind,live?"submitted":"changed");
    assert.deepEqual(f.wait,[5]);assert.equal(f.shell.length,1);
    assert.equal(f.read[2],f.read[5]);assert.equal(f.stdin.length,1);
    if(live)assert.equal(JSON.parse(f.stdin[0].chars).thread,id(40));
    else assert.equal(f.stdin[0].chars,"\x03");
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

test("a bare empty view in a batch is valid only at its exact view position",async()=>{
  const view=id(88),empty="No matching items in the remaining rows.";
  const q={...reads[2],view},index={id:board,type:"collection",view,items:[]};
  const f=setup();
  for (const rows of [[q],[reads[0],q],[q,reads[0]],[reads[0],q,reads[1]]]) {
    const blocks=rows.map(x=>block(x===reads[0]?1:4));
    f.r.push(text(rows.map((x,i)=>x===q?empty:row(blocks[i])).join("\n\n")));
    assert.deepEqual(await f.port.read(rows),rows.map((x,i)=>x===q?index:blocks[i]));
  }
  for(const [rows,reply] of [[[q],{...text(empty),isError:true}],[[reads[0]],text(empty)],
      [[q],text(empty+"\nNext page: cursor")],[[q,reads[0]],text(empty)],
      [[q,reads[0]],text(row(block(1))+"\n\n"+empty)]]){
    f.r.push(reply);
    await assert.rejects(()=>f.port.read(rows));
  }
});

test("the bridge for a published result has no Craft editing operation",async()=>{
  const f=setup();
  assert.equal("save" in f.port,false);
});

const agreed = async()=>true;
test("a terminal only runs the local module, with private stdin and an exact question",async()=>{
  const f=setup();
  f.s=[session(addr.slice(0,5)),session(addr.slice(5)),session("\naccepted\r\n")];
  assert.deepEqual(await f.port.write(route,undefined,agreed),{kind:"accepted",session:23});
  assert.equal(f.shell.length,1);
  assert.equal(f.shell[0].cmd,"python3 -IB modules/agent-system/lib/message.py /example/client.conf example-host /example/bin/codex");
  assert.equal(f.shell[0].tty,true);
  assert.equal(f.shell[0].workdir,"/test/craft");
  assert.ok(f.shell[0].justification.includes(question));
  assert.equal(f.stdin[0].chars,"");
  assert.deepEqual(JSON.parse(f.stdin[1].chars),{thread:route.target,card:task,space:id(87),source,text:"Автор · "+question});
  assert.equal(f.save.length,0);
});

test("a changed source after permission is rechecked before sending any text",async()=>{
  const f=setup();
  f.s=[session(addr),end("")];
  assert.equal((await f.port.write(route,undefined,async()=>false)).kind,"changed");
  assert.deepEqual(f.stdin.map(x=>x.chars),["\u0003"]);
  const g=setup();
  g.s=[session("unexpected"),end("")];
  assert.equal((await g.port.write(route,undefined,agreed)).kind,"invalid");
  assert.deepEqual(g.stdin.map(x=>x.chars),["\u0003"]);
});

test("approval denial never falls back and unknown output never proves delivery",async()=>{
  for(const steps of [[],[session(addr)]]){
    const f=setup();f.s=[...steps,new Error("auto review denied")];
    await assert.rejects(()=>f.port.write(route,undefined,agreed),/auto review denied/);
    assert.equal(f.shell.length,1);
    assert.equal(f.stdin.length,steps.length);
  }
  for (const kind of ["busy","unknown","denied","unsupported","wrong-target","disconnected","stopped"]) {
    const f=setup();
    f.s=[session(addr),end(kind,1)];
    assert.equal((await f.port.write(route,undefined,agreed)).kind,kind);
    assert.equal(f.shell.length,1);
  }
  for (const raw of ["","ok","unknown\naccepted","deliver","accepted extra"]) {
    const f=setup();
    f.s=[session(addr),end(raw)];
    assert.notEqual((await f.port.write(route,undefined,agreed)).kind,"accepted");
  }
});

test("a refusal identifies only the operation and explicit reason, never a guess or the raw exception",async()=>{
  const secret="private instruction or connection";
  for(const [cause,category] of [
    ["auto review denied","auto-review"],["automatic approval review rejected","auto-review"],
    ["automatic approval review blocked","auto-review"],["auto-review blocked","auto-review"],
    ["blocked by automatic approval review","auto-review"],["automatic review has blocked","auto-review"],
    ["confirmation required","approval"],["user confirmation is required","approval"],
    ["User declined to run command","approval"],["The operation requires user confirmation","approval"],
    ["User did not approve this command","approval"],["requires explicit user approval","approval"],
    ["пользователь отменил операцию","approval"],["требуется подтверждение","approval"],
    ["CONSENT_REQUIRED","approval"],["UserCancelled","approval"],
    ["approval is required","approval"],["approval required, Retry-After: 30","approval"],
    ["access forbidden 403","access"],["EACCES","access"],["approval required","approval"],
    ["401 Unauthorized","authentication"],["denied","unspecified"]]){
    for(const [steps,phase] of [[[],"launch"],[[session("")],"prompt"],[[session(addr)],"input"],
      [[session(addr),session("")],"result"],[[session(addr),new Error("connection reset")],"probe"]]){
      const f=setup();f.s=[...steps,new Error(cause+" "+secret)];
      await assert.rejects(f.port.write(route,undefined,agreed),e=>{
        assert.equal(e.phase,phase);assert.equal(e.category,category);
        assert.ok(!JSON.stringify(e).includes(secret) && !e.stack.includes(secret));
        return true;
      });
      assert.equal(f.shell.length,1);
      assert.equal(f.stdin.length,steps.length);
      assert.equal(f.stdin.filter(x=>x.chars).length,["input","result","probe"].includes(phase)?1:0);
    }
  }
});

test("a refusal or unexpected tool failure never re-enters a message after the handle disappears",async()=>{
  const member=block(3,{title:"Peer",properties:{state:"Работает",availability:"Принимает задачи"},
    content:[{id:id(23),type:"text",markdown:"[Написать в рабочий чат](https://chatgpt.com/local/"+id(40)+")"}]});
  const team=row({id:staff,type:"collection",items:[member]});
  const current=row(block(1,{properties:{},content:[]}));
  const req={staff,employee:reviewer,author:"Автор",card:task,source:task,text:question};
  for(const mode of ["attempt","submit"])
    for(const cause of [new Error("User declined to run command"),new Error("The operation requires user confirmation"),
      new Error("Action cancelled by the user, Retry-After: 30"),new Error("unrecognized tool failure"),
      new Error("Lost local configuration"),new Error("connection reset: aborted by user"),
      new Error("session not found: interrupted by the user"),new Error("User aborted: connection reset"),
      new Error("connection reset: отменено пользователем"),
      Object.assign(new Error("connection reset"),{code:"USER_ABORTED"}),
      Object.assign(new Error("connection reset"),{code:"CANCELED_BY_USER"}),
      Object.assign(new Error("response lost"),{name:"AbortError"}),
      Object.assign(new Error("connection reset"),{code:"USER_DECLINED"}),
      new Error("connection reset",{cause:"User declined to run command"}),
      new Error("connection reset",{cause:{statusCode:403}}),
      new Error("connection reset",{cause:{cause:{status:401}}}),
      new Error("connection reset",{cause:new Error("session not found",{cause:"permission denied"})}),
      new Error("response lost",{cause:{response:{status:403}}}),
      new Error("connection reset",{cause:{code:"USER_ABORTED"}}),
      new AggregateError([Error("connection reset"),"User denied the request"],"response lost"),
      Object.assign(new Error("session not found"),{status:403})]){
      for(const probe of [false,true]){
        const f=setup();
        f.r=Array(6).fill(text(team+"\n\n"+current));
        f.s=[session(addr),...(probe?[Error("connection reset")]:[]),cause,
          Error("session not found"),session(addr),end("accepted")];
        await assert.rejects(f.port.send(req,agreed,mode),e=>{
          assert.equal(e.phase,probe?"probe":"input");
          assert.ok(!e.stack.includes(cause.message));
          assert.equal(e.message,/^(unrecognized|Lost local)/.test(cause.message)?"terminal failed":"terminal denied");
          return true;
        });
        assert.deepEqual(f.wait,[]);assert.equal(f.shell.length,1);
        assert.equal(f.stdin.length,probe?2:1);assert.equal(f.stdin.filter(x=>x.chars).length,1);
      }
    }
});

test("nested causes preserve the explicit category without exposing details or stopping an ordinary retry",async()=>{
  const loop={statusCode:403};loop.cause=loop;
  for(const [cause,category] of [
    ["User declined to run command","approval"],[loop,"access"],[{statusCode:401},"authentication"],
    [new Error("network timeout",{cause:{code:"AUTO_REVIEW_DENIED"}}),"auto-review"],
    [{cause:{reason:"User refused command"}},"unspecified"],
    [{errors:[{message:"EPERM"}]},"access"]]){
    const f=setup();
    f.s=[new Error("connection reset PRIVATE",{cause})];
    await assert.rejects(f.port.write(route,undefined,agreed),e=>{
      assert.equal(e.category,category);assert.equal(e.phase,"launch");
      assert.ok(!e.stack.includes("PRIVATE")&&!JSON.stringify(e).includes("PRIVATE"));
      return true;
    });
    assert.equal(f.shell.length,1);assert.deepEqual(f.stdin,[]);
  }
  const loopback={code:"ECONNRESET"};loopback.cause=loopback;
  for(const cause of [loopback,"connection refused",new Error("socket hang up"),{statusCode:503}]){
    const f=setup();f.s=[session(addr),new Error("connection reset",{cause}),Error("session not found")];
    assert.equal((await f.port.write(route,undefined,agreed)).kind,"unknown");
    assert.equal(f.shell.length,1);assert.deepEqual(f.stdin.map(x=>!!x.chars),[true,false]);
  }
});

test("delivery confirmation is distinct from permission to perform an operation",async()=>{
  for(const loss of [
    "connection reset while waiting for delivery confirmation",
    "connection reset before confirmation of delivery",
    "response lost awaiting receipt confirmation",
    "network timeout while waiting for message acknowledgement",
    "connection reset by peer", "session not found", "socket hang up"
  ]){
    for(const probe of [true,false]){
      const f=setup();
      f.s=[session(addr),Error(probe?"response lost":loss),Error(probe?loss:"session not found")];
      assert.deepEqual(await f.port.write(route,undefined,agreed),{kind:"unknown"});
      assert.equal(f.shell.length,1);assert.deepEqual(f.stdin.map(x=>!!x.chars),[true,false]);
    }
    for(const cause of [loss+": confirmation required",loss+": cancelled by the user",loss+": permission denied"]){
      const f=setup();f.s=[session(addr),Error(cause),Error("session not found")];
      await assert.rejects(f.port.write(route,undefined,agreed),/terminal denied/);
      assert.equal(f.stdin.length,1);assert.equal(f.shell.length,1);
    }
  }
});

test("only validated local timing reaches authorization and no retry metadata reaches the chat",async()=>{
  const f=setup();
  f.s=[session(addr),end("accepted")];
  assert.equal((await f.port.write(route,{kind:"busy",elapsed:10017,required:10},agreed)).kind,"accepted");
  assert.match(f.shell[0].justification,/busy.*10017.*10/);
  assert.equal(JSON.parse(f.stdin[0].chars).text,"Автор · "+question);
  assert.ok(!f.stdin[0].chars.includes("10017"));
  for(const data of [{kind:"denied",elapsed:5000,required:5},{kind:"other",elapsed:5000,required:5},
    {kind:"busy",elapsed:9999,required:10},{kind:"unknown",elapsed:"5000",required:5}]) {
    const g=setup();
    await assert.rejects(()=>g.port.write(route,data,agreed));
    assert.equal(g.shell.length,0);
  }
});

test("malformed addresses and content never reach either tool",async()=>{
  const f=setup();
  await assert.rejects(()=>f.port.read([{id:task,depth:"1; bad"}]));
  for(const q of [{target:"--help"},{owner:route.target},{sender:route.target},
    {revision:"now"},{question:"a\nb"},{question:"/help"},{version:"x\nb"}])
    await assert.rejects(()=>f.port.write({...route,...q},undefined,agreed));
  assert.equal(f.shell.length+f.save.length+f.read.length,0);
});

test("verified worktrees may have a temporary suffix but never a relative path",async()=>{
  const repo="/test/snapshot.123/craft";
  const f=setup(repo);
  f.s=[session(addr),end("accepted")];
  assert.equal((await f.port.write(route,undefined,agreed)).kind,"accepted");
  assert.equal(f.shell[0].workdir,repo);
  for(const path of ["./craft","/test/../craft","/test/./craft","/test//craft",
                    "/test/.hidden/craft","/test/craft/","/test/craft\n","/test/project"]) {
    const invalid=setup(path);
    await assert.rejects(()=>invalid.port.write(route,undefined,agreed),/work directory/);
    assert.equal(invalid.shell.length,0);
  }
});

test("the terminal cannot force an early retry or turn a refusal into a delay",async()=>{
  for(const kind of ["busy","disconnected","unknown"]) {
    const f=setup();
    f.s=[session(addr),end(kind+" 35",1),session(addr),end("accepted")];
    assert.deepEqual(await f.port.write(route,undefined,agreed),{kind,retryAfter:35});
    await f.port.write(route,{kind,elapsed:35001,required:35,retryAfter:35,backoff:5},agreed);
    assert.match(f.shell[1].justification,/35001.*35/);
    assert.deepEqual(f.stdin[0].chars,f.stdin[1].chars);
  }
  for(const bad of ["denied 30","busy -1","busy 1.5","unknown 20\naccepted"]) {
    const f=setup();f.s=[session(addr),end(bad,1)];
    assert.equal((await f.port.write(route,undefined,agreed)).kind,"invalid");
  }
  for (const previous of [
      {kind:"busy",elapsed:5000,required:5,retryAfter:35,backoff:5},
      {kind:"busy",elapsed:34999,required:35,retryAfter:35,backoff:5},
      {kind:"unknown",elapsed:30000,required:30},
      {kind:"busy",elapsed:5000,required:5,retryAfter:5,backoff:10}]) {
    const f=setup();await assert.rejects(()=>f.port.write(route,previous,agreed));
    assert.equal(f.shell.length,0);
  }
});

test("after a lost response only read that same terminal, never re-enter the text",async()=>{
  for (const [tail,kind] of [[session("accepted\n"),"accepted"],[end("denied",1),"denied"],
      [end("busy 81",1),"busy"],[new Error("session not found"),"unknown"],
      [new Error("connection reset"),"unknown"]]) {
    const f=setup();f.s=[session(addr),new Error("response lost"),tail];
    const result=await f.port.write(route,undefined,agreed);
    assert.equal(result.kind,kind);
    if(kind==="busy")assert.equal(result.retryAfter,81);
    assert.deepEqual(f.stdin.map(c=>c.session_id),[23,23]);
    assert.equal(f.stdin[1].chars,"");
    assert.equal(f.shell.length,1);
  }
});

test("connection settings come only from a trusted, separately validated execution profile",async()=>{
  for(const args of [null,[],["a","b","c"],["/a","-x","/bin/codex"],["/a","ok","/bin/codex\n"],
      ["/a","host;cmd","/bin/codex"],["/a/../b","host","/bin/codex"],["/a","ok","/bin/other"]]) {
    const f=setup("/test/craft",args);
    await assert.rejects(()=>f.port.write(route,undefined,agreed),/profile/);
    assert.equal(f.shell.length,0);
  }
  const g=setup();
  g.s=[session(addr),end("accepted")];
  await g.port.write({...route,profile:["/other","other","/other/codex"]},undefined,agreed);
  assert.equal(g.shell[0].cmd,"python3 -IB modules/agent-system/lib/message.py /example/client.conf example-host /example/bin/codex");
  assert.ok(!g.stdin[0].chars.includes("example-host"));
});

test("the verified remote command name works without embedding a machine-specific path",async()=>{
  for(const name of ["codex","Codex","codex ","./codex","tools/codex","codex\n","other"]) {
    const f=setup("/test/craft",["/example/client.conf","example-host",name]);
    f.s=[session(addr),end("accepted")];
    if(name==="codex") {
      const result=await f.port.write(route,undefined,agreed);
      assert.equal(result.kind,"accepted");
      assert.deepEqual(f.shell.map(t=>t.cmd),["python3 -IB modules/agent-system/lib/message.py /example/client.conf example-host codex"]);
    } else {
      await assert.rejects(()=>f.port.write(route,undefined,agreed),/profile/);
      assert.equal(f.shell.length,0);
    }
  }
});

test("a lost terminal retains the longest server minimum from either response",async()=>{
  const failed=msg=>new Error(msg);
  for(const [input,tail,expected] of [
      ["429 Too Many Requests. Retry-After: 35",failed("session not found"),{kind:"unknown",retryAfter:35}],
      ["Retry-after: 35",end("",1),{kind:"unknown",retryAfter:35}],
      ["Retry-after: 35",failed("Retry-After: 75"),{kind:"unknown",retryAfter:75}],
      ["Retry-after: 35",end("busy 10",1),{kind:"busy",retryAfter:35}],
      ["Retry-after: 35",end("busy 71",1),{kind:"busy",retryAfter:71}],
      ["Retry-after: 35",end("disconnected",1),{kind:"disconnected",retryAfter:35}],
      ["Retry-After: 403",failed("session not found"),{kind:"unknown",retryAfter:403}],
      ["retry after 34.2",failed("lost"),{kind:"unknown",retryAfter:35}],
      ["retry-after: 17, retry-after: 38",failed("lost"),{kind:"unknown",retryAfter:38}],
      ["Retry-After: 35",end("denied",1),{kind:"denied"}],
      ["Retry-After: 35",end("accepted"),{kind:"accepted"}],
      ["Retry-After: 35",end("wrong-target",1),{kind:"wrong-target"}]]) {
    const f=setup();f.s=[session(addr),failed(input),tail];
    assert.deepEqual(await f.port.write(route,undefined,agreed),expected);
    assert.deepEqual(f.stdin.map(c=>c.session_id),[23,23]);
    assert.equal(f.stdin[1].chars,"");
    assert.equal(f.shell.length,1);
  }
  for(const tail of [failed("403 Forbidden"),failed("permission denied, Retry-After: 60")]) {
    const f=setup();f.s=[session(addr),failed("Retry-after: 35"),tail];
    await assert.rejects(()=>f.port.write(route,undefined,agreed));
  }
});

test("transport refusal is not permission denial, even when the response was lost",async()=>{
  for(const reason of ["Connection refused (os error 111)","connect ECONNREFUSED",
      "An existing connection was refused","TCP connection refused"]) {
    for(const errors of [
        [new Error("429 Retry-After: 35"),new Error(reason)],
        [new Error(reason),new Error("429 Retry-After: 35")],
        [new Error("429 Retry-After:35"),end("disconnected",1)]]) {
      const f=setup();f.s=[session(addr),...errors];
      const r=await f.port.write(route,undefined,agreed);
      assert.ok(["unknown","disconnected"].includes(r.kind));
      assert.equal(r.retryAfter,35);
      assert.equal(f.shell.length,1);
      assert.deepEqual(f.stdin.map(x=>!!x.chars),[true,false]);
    }
  }
  for(const reason of ["permission denied","403","access refused","approval rejected",
      "Connection refused: operation not permitted","Connection refused; access denied",
      "Connection refused: 401 Unauthorized","EACCES","EPERM","отказано в доступе"]) {
    for(const first of [true,false]) {
      const f=setup();
      f.s=[session(addr),...(first?[]:[new Error("connection reset")]),new Error(reason)];
      await assert.rejects(()=>f.port.write(route,undefined,agreed));
      assert.equal(f.stdin.length,first?1:2);
    }
  }
});

test("a failed terminal launch never enters text or retries an authorization failure",async()=>{
  const f=setup();f.s=[new Error("429 Retry-After: 35")];
  assert.deepEqual(await f.port.write(route,undefined,agreed),{kind:"unknown",retryAfter:35});
  assert.equal(f.stdin.length,0);
  for(const err of ["Connection refused: permission denied","403","approval rejected", "unclassified failure"]) {
    const g=setup();g.s=[new Error(err)];
    await assert.rejects(()=>g.port.write(route,undefined,agreed));
    assert.equal(g.stdin.length,0);
    assert.equal(g.shell.length,1);
  }
});

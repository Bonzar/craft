(function reviewTools(tools,{repo,delay,space}={}) {
  // Both capabilities come from the current session. The VM never gets
  // Craft credentials, a document body, or anyone's chat history.
  const uuid=/^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i;
  const stamp=/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-]\d\d:\d\d)$/;

  const check=(ok,what="unexpected tool response")=>{if (!ok) throw Error(what);};
  const ids=(...values)=>check(values.every(v=>typeof v==="string" && uuid.test(v)),"invalid id");
  async function pause(s) {
    const start=Date.now();
    if (delay) await delay(s);
    else {
      const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
      await sleep(s*1000);
      const left=s*1000-(Date.now()-start);
      if (left>0 && left<=s*1000) await sleep(left);
    }
    return Date.now()-start;
  }
  const plain=(s,n)=>check(typeof s==="string" && s.trim()===s && s.length>0 && s.length<=n &&
    !/[\p{C}\p{Zl}\p{Zp}'\\;]|:\/\/|^[-@]/u.test(s),"invalid text");
  function message(s) {
    plain(s,500);
    check(!/www\.|^\/|[<>\[\]]|[^\S ]/iu.test(s),"invalid message");
  }

  // Keep commands independent. Nothing copied from a document is a command.
  function query(q,cursor) {
    ids(q.id);
    check([-1,0,1,2].includes(q.depth),"invalid depth");
    if (q.view!==undefined) {
      ids(q.view);
      check(cursor===undefined && q.depth===1);
      return "collections items-get --collection "+q.id+" --view "+q.view+" --depth 0 --format markdown";
    }
    let cmd="blocks get "+q.id+" --depth "+q.depth+" --format json"+(q.metadata?" --fetchMetadata":"");
    if (cursor!==undefined) {
      check(typeof cursor==="string" && /^[\w/+=:-]{1,512}$/.test(cursor),"invalid cursor");
      cmd+=" --cursor "+cursor;
    }
    return cmd;
  }
  function responses(res) {
    check(Array.isArray(res?.content));
    return res.content.flatMap(b=>{
      check(b.type==="text" && typeof b.text==="string");
      return b.text.trim().split(/\n+(?=\{"data":|Collection: )/);
    });
  }
  const denied=s=>/denied|forbidden|unauthorized|permission|refused|rejected|\b40[13]\b|отказ|отклон|запрещ/i.test(s);
  const transient=s=>/^(?:(?:McpServerError|Error): )?(?:HTTP )?(?:429|50[234]|rate limit|Craft space request limit exceeded|network timeout|temporarily unavailable|connection (?:reset|failed))\b/i.test(s);
  function parse(queries,parts) {
    check(parts.length===queries.length,"incomplete batch");
    return parts.map((s,i)=>{
      const q=queries[i];
      if (q.view!==undefined) {
        // This output mode contains a JSON array below the collection header.
        // A partial page or an unexpected header cannot prove membership.
        const m=s.match(/^Collection: [^\r\n]* <([^>]+)>\nItems: (\d+)\nFormat: markdown\n\n(\[[\s\S]*\])$/);
        check(m && m[1]===q.id,"wrong collection or incomplete view");
        let rows;
        try {rows=JSON.parse(m[3]);} catch {throw Error("invalid view");}
        check(Array.isArray(rows) && rows.length===Number(m[2]) &&
          new Set(rows.map(b=>b.id)).size===rows.length,"incomplete view");
        const items=rows.map(b=>{
          ids(b.id);
          check(typeof b.title==="string" && b.properties && typeof b.properties==="object");
          return {id:b.id,type:"collectionItem",title:b.title,properties:b.properties};
        });
        return {block:{id:q.id,type:"collection",view:q.view,items}};
      }
      let page;
      try {page=JSON.parse(s);} catch {throw Error("incomplete read");}
      check(page?.data?.length===1 && Array.isArray(page.data) && page.data[0]?.id===queries[i].id,
        "mismatched page");
      return {block:page.data[0],cursor:page.nextCursor};
    });
  }
  async function batch(qs,cursor) {
    const command=qs.map(q=>query(q,cursor)).join("; ");
    let wait=5;
    for (;;) {
      let res;
      try {res=await tools.mcp__codex_apps__craft_craft_read({command});}
      catch(e) {
        if (denied(e.message) || !transient(e.message)) throw e;
        res={isError:true,content:[{type:"text",text:e.message}]};
      }
      const parts=responses(res);
      const error=parts.find(p=>!p.startsWith("{") && !p.startsWith("Collection: "));
      if (!res.isError && !error) return parse(qs,parts);
      check(error && !denied(error) && transient(error),"read failed");
      const after=Number(error.match(/retry[- ]after[: ]+(\d+)/i)?.[1]??0);
      check(Number.isSafeInteger(after) && after<=3600,"read throttled");
      await pause(Math.max(wait,after));
      wait=Math.min(60,wait*2);
    }
  }
  async function complete(q,{block,cursor}) {
    const seen=new Set();
    while (cursor!=null) {
      check(!seen.has(cursor),"repeated cursor");
      seen.add(cursor);
      const [page]=await batch([q],cursor);
      const key=block.type==="collection"?"items":"content";
      const header=b=>Object.entries(b).filter(([name])=>name!==key).sort(([a],[b])=>a.localeCompare(b));
      check(Array.isArray(block[key]) && Array.isArray(page.block[key]) && page.block[key].length &&
        JSON.stringify(header(block))===JSON.stringify(header(page.block)),"page changed");
      block[key].push(...page.block[key]);
      check(new Set(block[key].map(b=>b.id)).size===block[key].length,"overlapping pages");
      cursor=page.cursor;
    }
    return block;
  }
  async function read(qs) {
    check(Array.isArray(qs) && qs.length>0 && qs.length<=3);
    const pages=await batch(qs);
    return Promise.all(pages.map((page,i)=>complete(qs[i],page)));
  }

  async function write(r,previous,verify) {
    const {target,card,source,owner,sender,revision,question,version,author}=r;
    ids(space,target,card,source,owner,sender);
    check(card!==source && sender!==target && owner!==target &&
          typeof revision==="string" && stamp.test(revision) && Number.isFinite(Date.parse(revision)));
    message(question);
    message(author);
    const text=author+" · "+question;
    message(text);
    plain(version,160);
    check(typeof verify==="function" && typeof repo==="string" &&
      /^\/(?:[\w-][\w.-]*\/)*craft$/.test(repo),"expected a trusted work directory");
    let retry="";
    if (previous!==undefined) {
      const {kind,required,elapsed}=previous;
      check(["busy","disconnected","unknown"].includes(kind) && [5,10,20,40,60].includes(required)
        && Number.isSafeInteger(elapsed) && elapsed>=required*1000,"invalid retry evidence");
      retry=" После "+kind+" прошло "+elapsed+" мс при минимуме "+required+
        " с. Условия перепроверены. Возможен повтор сообщения и дополнительный ход.";
    }
    const justification="Передать вопрос назначенному проверяющему через Codex CLI. От "+author+" ("+sender+") к "+target+", владелец "+owner+". На проверке. Дело "+card+", материал "+source+
      ", версия "+JSON.stringify(version)+", отметка "+revision+". Вопрос «"+question+"»."+retry+
      " Только существующий чат, без чтения истории, установки и изменения прав.";
    let t=await tools.exec_command({cmd:"python3 -IB modules/agent-system/lib/message.py",
      workdir:repo,tty:true,sandbox_permissions:"require_escalated",justification,
      yield_time_ms:1300,max_output_tokens:130});
    const prompt="Сообщение в рабочий чат: ";
    const cancel=()=>tools.write_stdin({session_id:t.session_id,chars:"\u0003",yield_time_ms:1000});
    let sent=false, output="", empty=0;
    for (;;) {
      check(typeof t?.output==="string" && (t.session_id!=null || Number.isInteger(t.exit_code)),
        "command not admitted");
      output+=t.output;
      const signal=output.trim();
      if (sent && signal==="accepted" && (t.exit_code===0 || t.session_id!=null))
        return t.session_id==null ? {kind:"accepted"} : {kind:"accepted",session:t.session_id};
      if (t.session_id==null) {
        if (!sent || t.exit_code!==1 ||
            !["busy","unknown","disconnected","denied","wrong-target","stopped","unsupported"].includes(signal))
          return {kind:"invalid"};
        return {kind:signal};
      }
      let chars="";
      if (!sent && output.trimStart()===prompt) {
        let current;
        try {current=await verify();}
        catch(e) {await cancel();throw e;}
        if (current!==true) {await cancel();return {kind:"changed"};}
        chars=JSON.stringify({thread:target,space,card,source,text})+"\n";
        sent=true; output="";
      } else if (!sent && (!prompt.startsWith(output.trimStart()) || ++empty>5)) {
        await cancel();
        return {kind:"invalid"};
      }
      t=await tools.write_stdin({session_id:t.session_id,chars,
        yield_time_ms:chars?5000:10000,max_output_tokens:100});
    }
  }
  return {read,write,delay:pause};
})

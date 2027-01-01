(function reviewTools(tools,{repo,delay}={}) {
  // Both capabilities come from the current session. The VM never gets
  // Craft credentials, a document body, or anyone's chat history.
  const uuid=/^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i;
  const stamp=/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-]\d\d:\d\d)$/;
  const snapshot=/^\d+\.[a-f0-9]{64}$/;
  const check=(ok,what="unexpected tool response")=>{if (!ok) throw Error(what);};
  const ids=(...values)=>check(values.every(v=>typeof v==="string" && uuid.test(v)),"invalid id");
  const pause=delay??(s=>new Promise(resolve=>setTimeout(resolve,s*1000)));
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

  async function save({board,task,version,result,reviewer,next,expected}) {
    ids(board,task,result?.blockId,reviewer);
    check(new Set([board,task,result.blockId,reviewer]).size===4);
    plain(result.title,160);
    plain(version,160);
    message(next);
    check(typeof expected==="string" && stamp.test(expected) && Number.isFinite(Date.parse(expected)),
      "invalid original revision");
    // The connector has no atomic compare-and-set. Read the revision in
    // the same chain. A mismatched timestamp cannot name any Craft row.
    // The only fields this operation can write are Next and Status.
    const read=query({id:task,depth:0,metadata:true});
    const guarded='@1.data[0].metadata.lastModifiedAt.replace("'+expected+'","'+task+'")';
    const edit="collections items-update --collection "+board+" --id "+guarded+
      " --next '"+next+"' --status 'На проверке'";
    let res;
    try {res=await tools.mcp__codex_apps__craft_craft_write({command:read+"; "+edit});}
    catch(e) {
      if (denied(e.message) || !transient(e.message)) throw e;
      return "unknown";
    }
    // The actual card and reverse relation are always read back together.
    // Never replay a write after a lost response or parse a body as evidence.
    if (res?.isError) return denied(responses(res).join(" "))?"denied":"unknown";
    return "ok";
  }

  // Only these two fixed commands may cross the shell. The separate
  // interactive inputs are validated again by the installed client.
  const commands={
    status:"ssh -tt -F ../.craft-ssh/config craft-vm '~/.local/bin/company-handover status'",
    write:"ssh -tt -F ../.craft-ssh/config craft-vm '~/.local/bin/company-handover write'"
  };
  const address="Адреса и параметры: ", prompt="Сообщение коллеге без ссылок: ";
  function report(mode,output,code,sent) {
    const s=output.replace(/\r/g,"").trim().replace(/(?:^|\n)Connection to [\w.:-]+ closed\.$/,"").trim();
    if (code===255) {
      const broken=/^(?:Connection to [\w.:-]+ (?:closed by remote host|timed out)|Connection (?:reset|closed) by [\w.:-]+(?: port \d+)?|client_loop: send disconnect: Broken pipe|ssh: connect to host [\w.:-]+ port \d+: (?:Connection timed out|Connection refused|Network is unreachable))\.?$/;
      if ((!s && sent) || broken.test(s)) return {kind:"disconnected"};
      return {kind:denied(s)?"denied":"invalid"};
    }
    if (code===1 && sent && /^Неясно, дошло ли сообщение\.[^\n]*$/.test(s)) return {kind:"uncertain"};
    if (code===1 && sent && /^Рабочий чат начал обрабатывать сообщение\.[^\n]*$/.test(s))
      return {kind:"started"};
    if (code===1 && s.startsWith("Не удалось проверить связь.")) return {kind:"stopped"};
    if (code!==0) return {kind:"invalid"};
    if (["paused","unavailable","denied"].includes(s)) return {kind:s};
    if (mode==="outcome" && s==="success") return {kind:"uncertain"};
    if (mode==="outcome")
      return {kind:["ready","accepted","started","unknown","uncertain","not_sent"].includes(s)?s:"invalid"};
    if (s==="busy" || s==="busy yield") return {kind:s};
    if (mode==="write")
      return {kind:s==="recorded" || (s==="deliver" && sent)?s:"invalid"};
    const match=s.match(/^(ready|recorded) (\d+\.[0-9a-f]{64})$/);
    return match?{kind:match[1],snapshot:match[2]}:{kind:"invalid"};
  }

  async function call(mode,r) {
    const {target,card,source,owner,sender,revision,repeat}=r;
    ids(target,card,source,owner,sender);
    check(card!==source && sender!==target && owner!==target && typeof repeat==="boolean" &&
      typeof revision==="string" && stamp.test(revision) && Number.isFinite(Date.parse(revision)));
    const write=mode==="write";
    const command=write?"write":"status";
    if (write) {
      check(typeof r.snapshot==="string" && snapshot.test(r.snapshot));
      message(r.question);
    }
    check(typeof repo==="string" && /^\/(?:[\w-]+\/)*craft$/.test(repo),"expected a trusted work directory");
    const words=[target,card,source];
    if (mode==="outcome") words.push("--outcome");
    else {
      words.push("--review","--owner",owner,"--revision",revision,"--sender",sender);
      if (repeat) words.push("--repeat");
      if (write) words.push("--snapshot",r.snapshot);
    }
    const reason=write?"Разрешить один рабочий ход проверяющего по просьбе исполнителя?":
      "Разрешить чтение одной записи журнала связи без открытия чата и отправки?";
    const context=" На проверке. Карточка "+card+", материал "+source+", отметка "+revision+
      ". От "+sender+" к "+target+", владелец "+owner+". "+
      (repeat?"Актуальная просьба после задержки, повтор при отсутствии результата. ":"")+
      (write?"Вопрос по этой версии «"+r.question+"». ":"")+
      "Без чтения истории, смены прав и внешних действий.";
    let step=await tools.exec_command({cmd:commands[command],workdir:repo,tty:true,
      sandbox_permissions:"require_escalated",justification:reason+context,yield_time_ms:3800,max_output_tokens:360});
    let output="",phase=0,empty=0;
    for (;;) {
      check(typeof step?.output==="string" && (step.session_id!=null || Number.isInteger(step.exit_code)),
        "command not admitted");
      output+=step.output;
      if (step.session_id==null) return report(mode,output,step.exit_code,phase===2);
      const expect=phase===0?address:write && phase===1?prompt:null;
      let chars="";
      if (expect && output.trimStart()===expect) {
        chars=(phase===0?words.join(" "):r.question)+"\n";
        phase++; output=""; empty=0;
      } else if (expect && (!expect.startsWith(output.trimStart()) || ++empty>5)) {
        // Abort an unrecognized prompt without disclosing any other input.
        await tools.write_stdin({session_id:step.session_id,chars:"\u0003",yield_time_ms:1000});
        return {kind:"invalid"};
      }
      step=await tools.write_stdin({session_id:step.session_id,chars,
        yield_time_ms:chars?5000:10000,max_output_tokens:360});
    }
  }
  async function write(r) {
    const result=await call("write",r);
    if (result.kind!=="deliver") return result;
    // During a rollout the previous client can also print deliver on
    // a clean exit with no turn. Only its exact accepted outcome proves
    // admission. The journal lookup never opens the destination chat.
    const actual=await call("outcome",{...r,repeat:false});
    if (actual.kind==="accepted") return result;
    return actual.kind==="ready"?{kind:"uncertain"}:actual;
  }
  return {read,save,status:r=>call("status",r),outcome:r=>call("outcome",r),write,delay:pause};
})

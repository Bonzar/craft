(function reviewTools(tools,{repo,delay,space,profile,self}={}) {
  // The trusted caller supplies the local profile, never a document or message.
  const connection=Array.isArray(profile)?Array.from(profile):[];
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
  const emptyView="No matching items in the remaining rows.";
  // One text part may contain multiple pages and a trailing error. Find
  // the end of each JSON value before looking for diagnostic text. Braces,
  // quotes or a refusal in a user's record are never transport signals.
  function frames(value) {
    let text=value.trim();
    const parts=[];
    while(text) {
      check(parts.length<128,"too many response parts");
      const start=text.match(/^Collection: [^\r\n]*\nItems: \d+\nFormat: markdown\n\n(?=\[)/)?.[0].length;
      if(text===emptyView || text.startsWith(emptyView+"\n") || text.startsWith(emptyView+"\r\n")){
        parts.push({page:emptyView});
        text=text.slice(emptyView.length).trimStart();
      }else if(start || text.startsWith("{")){
        let depth=0,quoted=false,end;
        for(let i=start||0;i<text.length;i++){
          const c=text[i];
          if(quoted && c==="\\"){i++;continue;}
          if(c==='"')quoted=!quoted;
          if(quoted)continue;
          if(c==="{" || c==="[")depth++;
          if((c==="}" || c==="]") && !--depth){end=i+1;break;}
        }
        check(end && (end===text.length || /\s/.test(text[end])),"broken response");
        const page=text.slice(0,end),obj=JSON.parse(page.slice(start||0));
        if(start)parts.push({page});
        else parts.push({page:Array.isArray(obj?.data)?page:undefined,detail:obj});
        text=text.slice(end).trimStart();
      }else{
        const next=text.search(/\n+(?=\{|Collection: |No matching items in the remaining rows\.)/);
        parts.push({detail:next<0?text:text.slice(0,next).trimEnd()});
        text=next<0?"":text.slice(next).trimStart();
      }
    }
    return parts;
  }
  const retryHeader=()=>/\bretry[- ]after(?:[ \t]*:[ \t]*|[ \t]+)([A-Za-z]{3}, \d{2} [A-Za-z]{3} \d{4} \d\d:\d\d:\d\d GMT|\d+(?:\.\d+)?)/gi;
  function diagnostics(value,report) {
    // Error.cause may be a string, a response, another Error, or an
    // aggregate. Check each wrapper *before* accepting a network error.
    // Never log a stack, a command or a whole response. Fail closed if
    // the diagnostic chain cannot be inspected completely.
    const pending=[value],seen=new Set(),details=[];
    try {
      for(let i=0;i<pending.length;i++){
        if(i>=128)return;
        const part=pending[i];
        if(part==null || seen.has(part))continue;
        if(typeof part!=="object"){
          if(typeof part==="string" || typeof part==="number"){
            details.push(part);
            if(report && transient(String(part)))report.retry=true;
          }
          continue;
        }
        seen.add(part);
        if(report && (part.isError || part.error || part.errors?.length || part.cause ||
          [part.code,part.status,part.statusCode].some(s=>/^[45]\d\d$/.test(String(s)))))report.failure=true;
        if(Array.isArray(part)){
          if(part.length>128)return;
          pending.push(...part);
        }else for(const field of ["name","message","code","status","statusCode","reason",
          "cause","error","errors","response","data","detail","details","description","structuredContent"]){
          // A structured Craft page contains records, not diagnostics.
          if(field==="data" && Array.isArray(part.data) &&
             part.data.every(t=>uuid.test(t?.id) && typeof t.type==="string"))continue;
          const nested=part[field];
          if(nested!=null)pending.push(nested);
        }
        // The MCP error flag is optional. Only diagnostic text is relevant.
        // In particular, do not interpret a task body or staff name in a
        // successful data page as a denial or a wait time.
        if(Array.isArray(part.content)){
          if(part.content.length>128)return;
          for(const b of part.content)if(b?.type==="text" && typeof b.text==="string")
            for(const entry of frames(b.text)){
              if(entry.detail!=null)pending.push(entry.detail);
              if(report && part===value){
                if(entry.page)report.pages.push(entry.page);
                else if(typeof entry.detail==="string")report.errors.push(entry.detail);
                else report.failure=true;
              }
            }
        }
        const hint=v=>{
          if(typeof v==="number" || typeof v==="string")details.push("Retry-After: "+v);
          else if(Array.isArray(v))for(const h of v)if(typeof h==="number" || typeof h==="string")
            details.push("Retry-After: "+h);
        };
        for(const k of ["retryAfter","retryAfterSeconds","retry_after","retry-after","Retry-After"])hint(part[k]);
        const headers=part.headers;
        if(typeof Headers!=="undefined" && headers instanceof Headers)hint(headers.get("retry-after"));
        else if(Array.isArray(headers)){
          for(const pair of headers)if(Array.isArray(pair)&&/^retry-after$/i.test(pair[0]))hint(pair[1]);
        }else if(headers && typeof headers==="object"){
          for(const k of Object.keys(headers))if(/^retry-after$/i.test(k))hint(headers[k]);
        }
      }
    }catch{return;}
    return details.join(" | ");
  }
  function refusal(value) {
    const raw=diagnostics(value);
    if(raw===undefined)return "unspecified";
    const text=raw.replace(retryHeader(),"")
      .replace(/([a-z])([A-Z])/g,"$1 $2").replace(/[_-]+/g," ").replace(/\s+/g," ")
      .replace(/\b(?:connection (?:was )?refused|ECONNREFUSED)\b/gi,"");
    // Classification and retry prevention must use the same test. In
    // particular, a lost terminal cannot turn a required approval into
    // an unknown result that a later pass will automatically retry.
    if(/\bauto(?:matic)?(?: approval)?[ -]review (?:has )?(?:denied|rejected|blocked)\b|\b(?:denied|rejected|blocked) by (?:the )?auto(?:matic)?(?: approval)?[ -]review\b/i.test(text))return "auto-review";
    // A missing receipt is a delivery problem. Do not equate it with
    // a prompt for the user's permission. Preserve any separate refusal.
    const policy=text.replace(/\b(?:(?:delivery|receipt|submission|dispatch) confirmation|confirmation of (?:the )?(?:delivery|receipt|submission|dispatch))\b|подтверждени[ея] (?:доставки|получения)/gi,"");
    if(/\b(?:approval|consent|declined|not approve[ds]?)\b|подтвержден|согласи[ея]/i.test(policy) ||
       /\b(?:user confirmation|confirmation (?:is )?(?:required|needed|requested|pending|denied|rejected|blocked)|(?:requires?|needs?|requesting|awaiting|pending|waiting for) (?:explicit )?confirmation|please confirm)\b/i.test(policy))return "approval";
    if(/\b(?:cancel(?:led|ed|lation)?|abort(?:ed|ing| error)?|interrupt(?:ed|ion)?)\b|отмен[аеёуи]|прерван/i.test(
      text.replace(/\bconnection (?:was )?aborted(?: by peer)?\b(?! by (?:the )?user)/gi,"")))return "approval";
    if(/unauthori[sz]ed|authentication (?:is )?required|\b401\b/i.test(text))return "authentication";
    if(/\b(?:EPERM|EACCES|403|forbidden)\b|permission denied|access (denied|refused)/i.test(text))return "access";
    if(/denied|forbidden|not authori[sz]ed|permission|refused|rejected|not (?:permitted|allowed)|blocked by policy|отказ|отклон|запрещ/i.test(text))return "unspecified";
  }
  const denied=value=>refusal(value)!==undefined;
  // Only an identifiable transport loss can produce an uncertain
  // delivery. New tool exceptions must not silently authorize another
  // terminal just because a read of the previous terminal also failed.
  function lostTransport(error,probe=false){
    if(denied(error))return false;
    const text=String(error?.message??error).trim();
    // Only the read-back of a known interrupted terminal may report just "lost".
    if(probe && /^lost$/i.test(text))return true;
    return transient(text) || (/^retry[- ]after\b/i.test(text) && minimum(text)>0) ||
      /^(?:(?:response|session|connection) lost|lost (?:response|session|connection)|session not found|unknown session|(?:an existing |TCP )?connection (?:was )?(?:refused|aborted)|(?:connect )?ECONN(?:REFUSED|RESET|ABORTED)|ETIMEDOUT|EPIPE|socket hang up|network error)\b/i.test(text) ||
      /^(?:timed out|timeout|disconnected)$/i.test(text);
  }
  function minimum(value) {
    let seconds=0;
    for (const [,hint] of (diagnostics(value)??"").matchAll(retryHeader())) {
      const n=/^\d/.test(hint)?Number(hint):(Date.parse(hint)-Date.now())/1000;
      if (!Number.isNaN(n)) seconds=Math.max(seconds,Math.ceil(n));
    }
    return seconds;
  }
  const transient=s=>/^(?:(?:McpServerError|Error): )?(?:HTTP )?(?:429|50[0234]|rate limit|Craft space request limit exceeded|network timeout|temporarily unavailable|connection (?:reset|failed|refused)|ECONNREFUSED)\b/i.test(s);
  function parse(queries,parts) {
    check(parts.length===queries.length,"incomplete batch");
    return parts.map((s,i)=>{
      const q=queries[i];
      if (q.view!==undefined) {
        // Craft omits the collection header for a successful empty view.
        // This exact reply can never prove a positive assignment.
        if(s===emptyView)return {block:{id:q.id,type:"collection",view:q.view,items:[]}};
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
  class ReadRetry extends Error {
    constructor(after){super("incomplete read");this.after=after;}
  }
  async function batch(qs,cursor) {
    const command=qs.map(q=>query(q,cursor)).join("; ");
    let res;
    try {res=await tools.mcp__codex_apps__craft_craft_read({command});}
    catch(e) {
      // Check the entire error before treating its message as a timeout.
      if (denied(e))throw Error("read denied");
      res={isError:true,cause:e,content:[{type:"text",text:String(e?.message??e)}]};
    }
    const report={pages:[],errors:[]},detail=diagnostics(res,report);
    if(detail===undefined || denied(detail))throw Error("read denied");
    const {pages,errors,failure,retry}=report;
    check(res && (res.content==null || (Array.isArray(res.content) &&
      res.content.every(b=>b?.type==="text" && typeof b.text==="string" && b.text.trim()))),"read failed");
    if (!failure && !retry && !errors.length) return parse(qs,pages);
    const expired=s=>cursor!=null && /^(?:McpServerError: )?error\(CURSOR_INVALID\): Pagination cursor invalid: Space data changed\. Restart without cursor\.?$/i.test(s);
    check((errors.length || retry) && errors.every(e=>transient(e)||expired(e)),"read failed");
    const after=minimum(detail);
    check(Number.isSafeInteger(after) && after<=3600,"read throttled");
    throw new ReadRetry(after);
  }
  function append(block,page) {
    const key=block.type==="collection"?"items":"content";
    const header=b=>Object.entries(b).filter(([name])=>name!==key).sort(([a],[b])=>a.localeCompare(b));
    check(Array.isArray(block[key]) && Array.isArray(page.block[key]) && page.block[key].length &&
      JSON.stringify(header(block))===JSON.stringify(header(page.block)),"page changed");
    block[key].push(...page.block[key]);
    check(new Set(block[key].map(b=>b.id)).size===block[key].length,"overlapping pages");
  }
  async function snapshot(qs) {
    const pages=await batch(qs);
    const seen=qs.map(()=>new Set());
    // Complete one round at a time. Never let a sibling retry on its
    // own before a denial from this round has been taken into account.
    for(;;) {
      const active=pages.flatMap((p,i)=>p.cursor==null?[]:[i]);
      if(!active.length)return pages.map(p=>p.block);
      for(const i of active){
        check(!seen[i].has(pages[i].cursor),"repeated cursor");
        seen[i].add(pages[i].cursor);
      }
      const round=await Promise.allSettled(active.map(i=>batch([qs[i]],pages[i].cursor)));
      const errors=round.filter(r=>r.status==="rejected").map(r=>r.reason);
      if(errors.some(denied))throw Error("read denied");
      if(errors.length){
        const failure=errors.find(e=>!(e instanceof ReadRetry));
        if(failure)throw failure;
        throw new ReadRetry(Math.max(...errors.map(e=>e.after)));
      }
      for(const [j,i] of active.entries()) {
        const [part]=round[j].value;
        append(pages[i].block,part);
        pages[i].cursor=part.cursor;
      }
    }
  }
  let readRevision=0;
  async function read(qs) {
    check(Array.isArray(qs) && qs.length>0 && qs.length<=3);
    let wait=5;
    for(;;) {
      try {return await snapshot(qs);}
      catch(e){
        if(!(e instanceof ReadRetry))throw e;
        await pause(Math.max(wait,e.after));
        readRevision++;
        wait=Math.min(60,wait*2);
      }
    }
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
    const reason="Передать вопрос назначенному проверяющему через Codex CLI. От "+author+" ("+sender+") к "+target+", владелец "+owner+". На проверке. Дело "+card+", материал "+source+
      ", версия "+JSON.stringify(version)+", отметка "+revision+". Вопрос «"+question+"».";
    return terminal({thread:target,space,card,source,text},reason,previous,verify);
  }

  function terminalError(error,phase) {
    // A tool exception can include the command, the prompt or connection details.
    // Report where the call stopped, without forwarding the exception or
    // assuming a generic denial was an automatic approval decision.
    const category=refusal(error);
    if (!category) return Object.assign(Error("terminal failed"),{phase});
    const message=category==="auto-review"?"auto review denied":"terminal denied";
    return Object.assign(Error(message),{phase,category});
  }

  async function terminal(body,reason,previous,verify) {
    check(typeof verify==="function" && typeof repo==="string" &&
      /^\/(?:[\w-][\w.-]*\/)*craft$/.test(repo),"expected a trusted work directory");
    const absolute=path=>/^(?:\/[A-Za-z0-9._-]+)+$/.test(path) &&
      !path.split("/").some(x=>x==="." || x==="..");
    check(connection.length===3 && connection.every(arg=>typeof arg==="string") &&
      absolute(connection[0]) && /^[A-Za-z0-9][A-Za-z0-9_-]*$/.test(connection[1]) &&
      (connection[2]==="codex" || (absolute(connection[2]) && connection[2].endsWith("/codex"))),
      "invalid execution profile");
    let retry="";
    if (previous!==undefined) {
      const {kind,required,elapsed,backoff=required,retryAfter=0}=previous;
      check(["busy","disconnected","unknown"].includes(kind) && [5,10,20,40,60].includes(backoff)
        && Number.isSafeInteger(retryAfter) && retryAfter>=0 && required===Math.max(backoff,retryAfter)
        && Number.isSafeInteger(required*1000) && Number.isSafeInteger(elapsed)
        && elapsed>=required*1000,"invalid retry evidence");
      retry=" После "+kind+" прошло "+elapsed+" мс при минимуме "+required+
        " с. Условия перепроверены. Возможен повтор сообщения и дополнительный ход.";
    }
    const justification=reason+retry+
      " Одно внутреннее сообщение в существующий рабочий чат. Запуск хода получателя через codex exec resume --cloud. Перед вводом повторная сверка назначения. Без чтения истории, установки и изменения прав.";
    let sent=false, output="", empty=0, retryFloor=0;
    const interrupted=(kind="unknown",seconds=0)=>{
      const retryAfter=Math.max(retryFloor,seconds);
      if (!Number.isSafeInteger(retryAfter*1000)) return {kind:"invalid"};
      return retryAfter ? {kind,retryAfter} : {kind};
    };
    let t;
    try {
      t=await tools.exec_command({cmd:"python3 -IB modules/agent-system/lib/message.py "+connection.join(" "),
        workdir:repo,tty:true,sandbox_permissions:"require_escalated",justification,
        yield_time_ms:1300,max_output_tokens:130});
    } catch (e) {
      if (denied(e) || !transient(String(e))) throw terminalError(e,"launch");
      return interrupted("unknown",minimum(e));
    }
    const failure=signal=>{
      if (["denied","wrong-target","stopped","unsupported"].includes(signal)) return {kind:signal};
      const halt=/^stopped (dns|transport|timeout|conflict|quota|target|server|request|start|handshake|resume|command|local)$/.exec(signal);
      if(halt)return {kind:halt[1]};
      const status=/^(busy|disconnected|unknown)(?: ([1-9]\d*))?$/.exec(signal);
      if (!status) return {kind:"invalid"};
      return interrupted(status[1],Number(status[2]??0));
    };
    const prompt="Сообщение в рабочий чат: ";
    const cancel=async()=>{
      try {await tools.write_stdin({session_id:t.session_id,chars:"\u0003",yield_time_ms:1000});}
      catch(error) {throw terminalError(error,"cancel");}
    };
    let received;
    for (;;) {
      check(typeof t?.output==="string" && (t.session_id!=null || Number.isInteger(t.exit_code)),
        "command not admitted");
      output+=t.output;
      const signal=output.trim();
      // The helper prints one line. A complete failure is authoritative even
      // if the terminal disappears while we collect the exit status.
      if (sent && /(?:^|[\r\n])denied(?:$|[\r\n])/.test(signal) &&
          (received || t.session_id==null || signal!=="denied")) return {kind:"denied"};
      if (received) return signal===received ? failure(received) : {kind:"invalid"};
      if (sent && signal==="accepted" && (t.exit_code===0 || t.session_id!=null))
        return t.session_id==null ? {kind:"accepted"} : {kind:"accepted",session:t.session_id};
      if (t.session_id==null) {
        if (!sent && denied(signal))return {kind:"denied"};
        if (!sent || t.exit_code!==1) return {kind:"invalid"};
        return failure(signal);
      }
      if (sent && signal && /[\r\n]$/.test(output) && failure(signal).kind!=="invalid") received=signal;
      let chars="";
      if (!sent && output.trimStart()===prompt) {
        let current;
        try {current=await verify();}
        catch(e) {await cancel();throw e;}
        if (current!==true) {await cancel();return {kind:"changed"};}
        chars=JSON.stringify(body)+"\n";
        sent=true; output="";
      } else if (!sent && (!prompt.startsWith(output.trimStart()) || ++empty>5)) {
        await cancel();
        return {kind:"invalid"};
      }
      const session_id=t.session_id;
      try {
        t=await tools.write_stdin({session_id,chars,
          yield_time_ms:chars?5000:10000,max_output_tokens:100});
      } catch (error) {
        if (!sent || !lostTransport(error)) throw terminalError(error,!sent?"prompt":chars?"input":"result");
        if (denied(signal))return {kind:"denied"};
        retryFloor=Math.max(retryFloor,minimum(error));
        const lost=()=>{
          if (received) return failure(received);
          if (signal==="denied" || signal==="wrong-target" || signal==="unsupported" ||
              /^stopped(?: |$)/.test(signal)) return failure(signal);
          return interrupted();
        };
        // The input may have arrived. Read the original terminal once without
        // repeating it. If the handle was lost, the caller rechecks the case
        // after backoff before even asking for another terminal.
        try {
          t=await tools.write_stdin({session_id,chars:"",yield_time_ms:10000,max_output_tokens:100});
        } catch (probe) {
          if (!lostTransport(probe,true)) throw terminalError(probe,"probe");
          retryFloor=Math.max(retryFloor,minimum(probe));
          return lost();
        }
        if (!t || (!t.output?.trim() && t.session_id==null && !output.trim())) return lost();
      }
    }
  }
  // The caller owns the promises. There is no server, storage, or timer
  // outside this call. Release the slot as soon as the target starts.
  const outgoing=new Set();
  async function enqueue(key,run) {
    // Reserve before the first read. A review can name a colleague while
    // another call uses their ID. Match both until the name is resolved.
    const earlier=[...outgoing];
    let release,blocked=false;
    const slot={key,passed:new Set(),done:new Promise(resolve=>{release=resolve;})};
    outgoing.add(slot);
    async function turn(employee,name) {
      // An unresolved name may be a temporary alias of a colleague that a
      // later call has already passed. Never reverse those two submissions.
      if(slot.passed.has(employee))return "changed";
      slot.key=employee;
      slot.passed.clear();
      const prior=earlier.filter(x=>{
        if(uuid.test(x.key))return x.key===employee;
        if(x.key===name)return true;
        x.passed.add(employee);
        return false;
      });
      earlier.length=0;
      if(!prior.length)return "ready";
      const refusals=await Promise.all(prior.map(x=>x.done));
      return refusals.some(Boolean)?"denied":"waited";
    }
    try {
      const result=await run(turn);
      blocked=result.kind==="stopped" && result.detail==="denied";
      return result;
    } catch(error) {
      blocked=denied(error);
      throw error;
    } finally {
      outgoing.delete(slot);
      release(blocked);
    }
  }

  async function send(input,current,mode="preview") {
    check(input && typeof current==="function" && ["preview","submit","attempt"].includes(mode));
    const {staff,employee,author,text,card,source,notice}=input;
    ids(staff,employee);
    check(staff!==employee);
    if(self!==undefined) {ids(self); check(![staff,employee].includes(self));}
    const linked=card!==undefined || source!==undefined;
    // Only a caller with a recoverable source can yield to a future pass.
    // A retry result is not a receipt and does not persist a message.
    check(mode!=="attempt" || linked,"missing retry source");
    if (linked) {
      ids(space,card,source);
      check(![staff,employee].includes(card) && ![staff,employee].includes(source));
    }
    const limited=notice!==undefined;
    if (limited) {
      ids(self);
      check(["consult","clarify"].includes(notice) && linked && source!==card &&
        ![staff,employee,card,source].includes(self) &&
        Object.keys(input).every(k=>["employee","staff","card","source","notice"].includes(k)));
    } else {
      message(author); message(text); message(author+" · "+text);
    }
    const chat=/^\[Написать в рабочий чат\]\(https:\/\/chatgpt\.com\/local\/([a-f0-9-]{36})\)$/i;
    const addresses=p=>(p.content??[]).map(b=>b.markdown?.match(chat)?.[1].toLowerCase()).filter(Boolean);
    const queries=[{id:staff,depth:2}];
    if (linked) queries.push({id:card,depth:-1,metadata:true});
    const members=v=>v?.relations?.map(x=>x.blockId).sort();
    // Compare all source fields, including collection rows and their typed
    // properties. Object key order is immaterial. Array order is significant.
    function material(value) {
      if(Array.isArray(value))return value.map(material);
      if(!value || typeof value!=="object")return value;
      return Object.fromEntries(Object.keys(value).sort().map(k=>[k,material(value[k])]));
    }
    function completeSource(block) {
      if(!block || !uuid.test(block.id))return false;
      if(block.type==="collection" && !Array.isArray(block.items))return false;
      return [block.items,block.content].every(children=>children==null ||
        (Array.isArray(children) && children.every(completeSource)));
    }
    const direct="Принимает задачи",consult="По согласованию";
    const active=p=>p?.state==="Работает" && [direct,consult].includes(p.availability);
    function signedQuestion(b) {
      if(b.type!=="text" || typeof b.markdown!=="string")return false;
      const body=b.markdown.replace(/\x60[^\x60]*\x60/g,"").replace(/^\s*>.*$/gm,"").trim()
        .replace(/^\[[^\]]+\]\(date:\/\/[^)]+\)\s*(?:·\s*)?/,"").replace(/^\*{1,2}/,"");
      return body.match(/^\[[^\]]+\]\(block:\/\/([a-f0-9-]+)\)/i)?.[1]===self &&
        body.includes("](block://"+employee+")");
    }
    function canNotify(person,actor,job,part) {
      if (!actor || actor.type!=="collectionItem" || !active(actor.properties) ||
          typeof actor.title!=="string" || !/^\p{L}[\p{L}\p{N}-]{0,47}$/u.test(actor.title) ||
          !signedQuestion(part))return false;
      const p=person.properties,fields=job.properties;
      if (notice==="consult") {
        const open=job.taskInfo?.state==="todo" || (job.type==="collectionItem" &&
          ["В плане","Назначена","В работе","На проверке","На решении","Ждём"].includes(fields?.status));
        return open && p.availability===consult && p.manager?.reference?.blockId===self;
      }
      if(job.type!=="collectionItem" || !["В работе","На проверке","На решении","Ждём"].includes(fields?.status) ||
          ![p.availability,actor.properties.availability].includes(consult))return false;
      const parties=[fields.owner,fields.assignee,fields.reviewer].flatMap(v=>{
        const ids=members(v);return ids?.length===1?ids:[];
      });
      return parties.includes(self) && parties.includes(employee);
    }
    let route,target,by,recipient;
    async function inspect() {
      const [team,job]=await read(queries);
      const revision=readRevision;
      check(team.type==="collection" && Array.isArray(team.items),"incomplete staff");
      const people=team.items.filter(p=>p.id===employee);
      if(people.length!==1 || people[0].type!=="collectionItem")return false;
      const [person]=people,links=addresses(person),p=person.properties;
      if (!active(p) || (!limited && p.availability!==direct) || links.length!==1 || !uuid.test(links[0]) ||
          team.items.some(other=>other!==person && addresses(other).includes(links[0])))return false;
      const parts=linked && card!==source ? job.content?.filter(b=>b.id===source) : [job];
      if(parts?.length!==1 || (linked && !completeSource(parts[0])))return false;
      const actors=self!==undefined?team.items.filter(b=>b.id===self):[];
      if(!limited && self!==undefined && (actors.length!==1 || actors[0].type!=="collectionItem" ||
          actors[0].title!==author || !active(actors[0].properties)))return false;
      if(limited && (actors.length!==1 || !canNotify(person,actors[0],job,parts[0])))return false;
      const name=limited?actors[0].title:author;
      // A later note elsewhere in the case is not a new version of this request.
      const fields=job?.properties;
      const mark=JSON.stringify([links[0],person.title,p.role,p.availability,p.manager?.reference?.blockId,
        name,fields?.version,fields?.due,
        fields?.status,members(fields?.owner),members(fields?.assignee),members(fields?.reviewer),
        fields?.result?.reference?.blockId,fields?.review?.reference?.blockId,material(parts[0])]);
      if(route!==undefined && mark!==route)return false;
      if(await current(job,person)!==true)return false;
      route=mark;target=links[0];by=name;recipient=person.title;
      return revision===readRevision?true:"refresh";
    }
    async function verify() {
      // The caller can read related decisions after the roster. If that
      // read suspended, recheck the roster and assignment as well.
      for(;;) {
        const state=await inspect();
        if(state!=="refresh")return state;
      }
    }
    if (mode==="preview") return {kind:await verify()?"preview":"changed"};
    return enqueue(employee,async turn=>{
      if(!await verify())return {kind:"changed"};
      const position=await turn(employee,recipient);
      if(position==="denied")return {kind:"stopped",detail:"denied"};
      if(position==="changed" || (position==="waited" && !await verify()))return {kind:"changed"};
      const body=limited?{thread:target,space,source,author:by,notice}:
        {thread:target,text:by+" · "+text,...(linked?{space,card,source}:{})};
      const reason="Передать рабочее сообщение через Codex CLI от "+by+
        " сотруднику "+employee+" в чат "+target+". "+
        (linked?"Дело "+card+", материал "+source+". ":"")+
        (limited?"Только подписанная ссылка, вид "+notice+", автор "+self+".":"Текст «"+text+"».");
      let wait=5,previous,unavailable=false;
      for(;;) {
        const result=await terminal(body,reason,previous,verify);
        if (result.kind==="accepted") {
          const submitted={kind:"submitted"};
          if(result.session!==undefined)submitted.session=result.session;
          if(unavailable)submitted.notice="queue-unavailable";
          return submitted;
        }
        if (result.kind==="changed")return result;
        if (!["busy","disconnected","unknown"].includes(result.kind))
          return {kind:"stopped",detail:result.kind};
        const retryAfter=result.retryAfter??0,required=Math.max(wait,retryAfter);
        if(mode==="attempt")return {kind:"retry",detail:result.kind,retryAfter:required};
        if(result.kind==="busy" && typeof port.onBusy==="function") {
          try {await port.onBusy(card);}
          catch(error) {
            if (denied(error))throw error;
            unavailable=true;
          }
        }
        const elapsed=await pause(required);
        if(!Number.isSafeInteger(elapsed) || elapsed<required*1000)return {kind:"unconfirmed",detail:"delay"};
        if(!await verify())return {kind:"changed"};
        previous={kind:result.kind,required,elapsed,backoff:wait,retryAfter};
        wait=Math.min(60,wait*2);
      }
    });
  }
  const port={read,write,delay:pause,send,enqueue};
  return port;
})

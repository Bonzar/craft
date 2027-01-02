(function outcomeQueue(io,{board,projects,inbox,staff,customer,from}) {
  // A work item may have ended while its requester is still waiting. Only
  // ask the current internal owner to review it. Never send to a customer,
  // edit a card, infer delivery from an answer, or replay free-form text.
  const id=s=>typeof s==="string" && /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i.test(s);
  function check(ok){if(!ok)throw Error("incomplete outcome queue");}
  const key=s=>typeof s==="string"?s.toLowerCase():undefined;
  const roots=[board,projects,inbox,staff];
  check(roots.every(id) && new Set(roots.map(key)).size===4);
  check([customer,from].every(n=>typeof n==="string" && /^[\p{L}][\p{L}-]{0,47}$/u.test(n)));
  const stopped=new Set(["Закрыта","Ждём","Отменена"]);
  const taskStates=new Set([...stopped,"В плане","Назначена","В работе","На проверке","На решении"]);
  const projectStates=new Set(["В работе","Ждём","Завершён","Остановлен"]);
  const roles=new Set([customer,customer+" через Дота","Пользователь","Инвестор"]);
  // A heading is a search hint, never a sender credential. The caller
  // verifies the actual originating request, version, rights and delivery.
  const who="(?:"+customer+"(?: через Дота)?|Пользователь|Инвестор)";
  const by="от "+from;
  const boundary="(?=$|[ ·,:—–]|[.!?;…](?=$| ))";
  const attribution=new RegExp("(?:^"+who+"|(?:^| )"+by+")"+boundary,"iu");
  const hint=new RegExp("(?:^|[^\\p{L}\\p{N}_-])(?:"+who+"|"+by+")(?=$|[^\\p{L}\\p{N}_-])","iu");
  const date=/^\[[^\]\r\n]+\]\(date:\/\/\d{4}-\d{2}-\d{2}\) *(?:[·—–:,-] *)?/u;
  const end="(?=$| *[·,:—–]|[.!?;…](?=$| ))";
  const signed=new RegExp("^"+who+end,"iu");
  const forwarded=new RegExp("^(?:[^.!?;…\\[\\]<>]{1,96} )?"+by+end,"iu");
  function byline(b) {
    if(b.type!=="text" || typeof b.markdown!=="string")return "";
    // Emphasis is presentational. A separately bold date can be the first
    // span, with the actual byline outside it. Read the entire first line.
    const line=b.markdown.split(/[\r\n]/,1)[0].replace(/\*\*/gu,"").trim().replace(/\s+/gu," ");
    return line.replace(date,"");
  }
  function direct(b) {
    const header=byline(b);
    if(/^(?:>|~|["«]|\\>|#)/.test(header))return false;
    if(!b.listStyle && !b.indentationLevel && attribution.test(header))return "direct";
    // A plausible byline in an unfamiliar format warrants review only.
    return hint.test(header)?"check":false;
  }
  const explicit=b=>direct(b)&&(signed.test(byline(b))||forwarded.test(byline(b)));
  function rows(block,root) {
    check(key(block?.id)===key(root) && block.type==="collection" && block.view==null && Array.isArray(block.items) &&
      block.items.every(t=>id(t?.id) && t.type==="collectionItem" && Array.isArray(t.content) &&
        t.properties && typeof t.properties==="object" && !Array.isArray(t.properties)));
    return block.items;
  }
  // Compare only the relevant case, never freshness of the entire board.
  function snapshot(value) {
    const order=x=>Array.isArray(x)?x.map(order):x&&typeof x==="object"?
      Object.fromEntries(Object.keys(x).sort().map(k=>[k,order(x[k])])):x;
    return JSON.stringify(order(value));
  }
  const header=t=>[t.id,t.title,t.metadata?.lastModifiedAt,t.properties];
  const cites=(b,target)=>b.type==="text" && typeof b.markdown==="string" &&
    b.markdown.toLowerCase().includes("](block://"+key(target)+")");
  async function discover(beforeClose) {
    const [tasks,groups,requests]=await io.read([
      {id:board,depth:2,metadata:true},{id:projects,depth:2,metadata:true},
      {id:inbox,depth:2,metadata:true}
    ]);
    const cases=rows(groups,projects),incoming=rows(requests,inbox),work=rows(tasks,board);
    // Resolve every typed reference to the record as returned by Craft.
    // Preserve the record's original spelling for direct reads and sends.
    const seen=new Map(roots.map(s=>[key(s),s]));
    for(const row of [...work,...cases,...incoming])for(const block of [row,...row.content]){
      check(id(block?.id)&&!seen.has(key(block.id)));
      seen.set(key(block.id),block.id);
    }
    const resolve=v=>id(v)?seen.get(key(v))??key(v):undefined;
    const link=x=>resolve(x?.reference?.blockId);
    const one=x=>x?.relations?.length===1?resolve(x.relations[0]?.blockId):undefined;
    if(beforeClose!==undefined){
      beforeClose=resolve(beforeClose);
      check([...work,...cases,...incoming].some(t=>t.id===beforeClose));
    }
    const target=work.find(t=>t.id===beforeClose);
    const parent=target?one(target.properties.project):beforeClose;
    if(target?.properties.project!=null)check(cases.some(t=>t.id===parent));
    const entries=[],claims=new Map(),letters=new Map(),assignments=new Map();
    for(const row of incoming)for(const b of [row,...row.content])letters.set(key(b.id),row);
    // Keep an independent index of *assignments*, including references
    // which do not yet qualify for delivery. Work can be missing or stale.
    for(const [scope,rows] of [["task",work],["project",cases]])for(const t of rows){
      const source=link(t.properties.source);
      if(!source)continue;
      if(!assignments.has(source))assignments.set(source,[]);
      const group=scope==="task"?one(t.properties.project):t.id;
      assignments.get(source).push({scope,card:t.id,group});
    }
    const sourceRow=t=>{
      const source=link(t.properties.source);
      return id(source)?letters.get(key(source)):undefined;
    };
    // Work on a project brief can continue after an earlier answer. Group
    // the brief only when *every* assignment has the same project and owner.
    // Never use a shared employee name, assignee, or a link in free text.
    const series=new Map();
    for(const project of cases)for(const request of project.content.filter(explicit)){
      const tasks=work.filter(t=>link(t.properties.source)===request.id)
        .sort((a,b)=>a.id.localeCompare(b.id));
      if(tasks.length<2)continue;
      const owner=one(project.properties.owner);
      const consistent=id(owner) && !seen.has(key(owner)) && projectStates.has(project.properties.status) &&
        tasks.every(t=>one(t.properties.project)===project.id && one(t.properties.owner)===owner &&
          taskStates.has(t.properties.status) && (t.properties.result==null ||
            t.content.some(b=>b.id===link(t.properties.result))) &&
          !cases.some(p=>p!==project && Array.isArray(p.properties.tasks?.relations) &&
            p.properties.tasks.relations.some(x=>resolve(x?.blockId)===t.id))) &&
        (assignments.get(request.id)??[]).every(t=>t.group===project.id);
      series.set(request.id,tasks);
      if(consistent)continue;
      const parent={request:request.id,scope:"project",card:project.id,group:project.id};
      claims.set(request.id,new Map([[project.id,parent]]));
      for(const row of assignments.get(request.id)??[])claims.get(request.id).set(row.card,{...row,request:request.id});
      entries.push({...parent,kind:"check"});
    }
    // Sharing a record for evidence does not assign every request in it.
    // Only a reference to the record itself or Work owns the whole case.
    // A reference to a paragraph can claim precisely that paragraph.
    function incomingRequests(job) {
      const source=link(job.properties.source),out=new Set();
      for(const row of incoming){
        const route=link(row.properties.work);
        const whole=route===job.id || source===row.id;
        if(whole && roles.has(row.properties.from))out.add(row);
        for(const b of row.content){
          if((b.id===source && direct(b)) || (whole && explicit(b)))out.add(b);
        }
      }
      return out;
    }
    // A linked name can be the signer, not a second decision. Resolve
    // IDs against the staff collection only on demand. No arbitrary
    // links, staff conversations or document labels are consulted.
    let people;
    async function staffLink(k){
      if(seen.has(key(k)))return false;
      if(!people){
        const [directory]=await io.read([{id:staff,depth:1}]);
        check(key(directory?.id)===key(staff) && directory.type==="collection" &&
          directory.view==null && Array.isArray(directory.items));
        people=new Set();
        for(const t of directory.items){
          const employee=key(t?.id);
          check(t?.type==="collectionItem" && id(employee) && !seen.has(employee) && !people.has(employee));
          people.add(employee);
        }
      }
      return people.has(key(k));
    }
    // Include decisions and possible receipts from the same project even
    // when the writer filed them under an older, deferred task. A link
    // outside this set is never followed or treated as live evidence.
    async function add(scope,job,project,request,{ambiguous,needsCitation}={}) {
      const children=series.get(request.id);
      if(children && scope==="task")return;
      const card=job.id,p=job.properties,employee=one(p.owner);
      const result=scope==="task" && p.result!=null;
      const material=result?link(p.result):job.content.includes(request)?request.id:card;
      const letter=letters.get(key(request.id));
      const item={scope,card,request:request.id,employee,material,group:project?.id,letter:letter?.id};
      const cards=new Set([job]);
      if(project){
        cards.add(project);
        for(const t of work)if(one(t.properties.project)===project.id)cards.add(t);
      }
      const workIds=new Set([...cards].map(t=>t.id));
      const sources=new Set([...cards].map(sourceRow).filter(Boolean));
      for(const row of incoming)if(row===letter || sources.has(row) ||
        workIds.has(link(row.properties.work)))cards.add(row);
      const parts=[...cards].flatMap(t=>t.content);
      const refs=parts.filter(b=>b.id!==request.id && cites(b,request.id));
      // The parent can owe a separate decision on a paragraph in its
      // own body even when a child uses it as background. Retain the
      // task's own handoff when the references point exclusively to its
      // result. A question naming that result among other decisions is
      // insufficient to transfer the whole project request to the task.
      // Closing a card may expand visibility, never change ownership.
      const inParent=scope==="task" && project?.content.includes(request) && explicit(request);
      const sharedResult=inParent && result && id(material) && refs.length && refs.every(b=>cites(b,material));
      // Check each mixed citation on its own. A question elsewhere in the
      // project cannot disambiguate it. When owners differ, even a missing
      // third target may have been the decision to which the result was attached.
      const different=inParent && one(project.properties.owner)!==employee;
      let mixed=false;
      if((sharedResult || different) && result && id(material)){
        review:for(const b of refs)if(cites(b,material)){
          for(const m of b.markdown.matchAll(/\]\(block:\/\/([\da-f-]{36})\)/gi)){
            const k=resolve(m[1]);
            if(!k || k===request.id || k===material || k===b.id || k===job.id || k===project.id)continue;
            if(parts.some(t=>t.id===k) || (different && !await staffLink(k))){
              mixed=true;break review;
            }
          }
        }
      }
      if(inParent && taskStates.has(p.status) && !stopped.has(p.status) && !sharedResult && !mixed)return;
      // Register claims even when the new claimant has no receipt or
      // decision yet. Such a change must invalidate an in-flight attempt.
      if(!claims.has(request.id))claims.set(request.id,new Map());
      claims.get(request.id).set(card,item);
      // The calculation may just be attached to a separate decision.
      // Never resolve competing material by the number or order of
      // links. Keep both records visible, with no transfer capability.
      if(mixed){
        claims.get(request.id).set(project.id,{scope:"project",card:project.id,group:project.id,request:request.id});
        entries.push({...item,kind:"check"});return;
      }
      // Use exactly the same evidence for qualification, review and
      // terminal rechecks. A status change must not narrow the search.
      if(needsCitation && !refs.length)return;
      const inconsistent=[...sources].some(t=>t.properties.work!=null &&
        !workIds.has(link(t.properties.work)) && t.content.some(b=>refs.includes(b)));
      if(ambiguous || inconsistent || direct(request)==="check" || !id(employee) || seen.has(key(employee)) ||
         !id(material) || (result && !job.content.some(b=>b.id===material))){
        entries.push({...item,kind:"check"});return;
      }
      const references=refs.map(b=>b.id);
      const targets=new Set(refs.flatMap(b=>Array.from(b.markdown.matchAll(/\]\(block:\/\/([\da-f-]{36})\)/gi),
        m=>key(m[1]))));
      const linked=parts.filter(b=>targets.has(key(b.id)));
      const relevant=[...cards].filter(t=>t===job || t===project || t===request ||
        link(t.properties.source)===request.id || sourceRow(t)?.content.some(b=>refs.includes(b)) ||
        t.content.some(b=>b===request||refs.includes(b)||linked.includes(b)));
      if(children)item.tasks=children.map(t=>({card:t.id,result:link(t.properties.result)??null}));
      const stamp=snapshot([scope,relevant.map(header),request,refs,linked,
        children?.map(t=>[header(t),t.content])]);
      entries.push({...item,kind:"outcome",job,project,origin:request,stamp,refs,linked,references,result});
    }
    for(const job of work) {
      const p=job.properties,card=job.id,origin=link(p.source);
      const project=cases.find(t=>t.id===one(p.project));
      const inspectAll=stopped.has(p.status)||beforeClose!==undefined;
      // Follow the task's own source first, including later instructions
      // in projects that originally came from someone else.
      const directRequests=[...job.content,...(project?.content??[])].filter(t=>t.id===origin && direct(t));
      const sources=new Set([...directRequests,...job.content.filter(explicit),...incomingRequests(job)]);
      for(const request of sources){
        // A task can resume, or return to the plan, while the sender is
        // waiting for an available channel. Retain its own answered
        // requests. Separate project decisions are handled below.
        const letter=incoming.find(t=>t===request || t.content.includes(request));
        const route=link(letter?.properties.work);
        const deferred=p.status==="В плане" && p.started;
        const mismatch=letter?.properties.work!=null && (!id(route) || (route!==card && route!==project?.id));
        await add("task",job,project,request,{
          ambiguous:mismatch || (p.project!=null && !project) || !taskStates.has(p.status),
          needsCitation:!inspectAll && !deferred && !letter?.properties.answer?.trim?.()
        });
      }
    }
    for(const project of cases) {
      // The project can owe a separate decision even when no task has
      // finished. Don't turn a mere mention in a colleague's note into one.
      const sources=new Set([...project.content.filter(explicit),...incomingRequests(project)]);
      for(const request of sources){
        // Resolve assignments before testing for a decision. A task in
        // this project represents it even when its answer isn't ready.
        // A task in a different project cannot mask this project's claim.
        const assignedHere=claims.get(request.id);
        if(assignedHere && [...assignedHere.values()].some(t=>t.group===project.id))continue;
        const assigned=work.filter(t=>link(t.properties.source)===request.id);
        // A forwarded brief attached to a future task alone is not a
        // decision. Include work moved back to plan after starting, or
        // when a response was filed on any task of this same project.
        const forwarded=assigned.length && request.type==="text" && !signed.test(byline(request));
        const deferred=assigned.some(t=>t.properties.status==="В плане" && t.properties.started ||
          series.has(request.id) && stopped.has(t.properties.status));
        const letter=letters.get(key(request.id));
        const answered=letter?.properties.answer?.trim?.();
        const route=letter?.properties.work;
        const conflict=(route!=null && link(route)!==project.id) ||
          assigned.some(t=>one(t.properties.project)!==project.id);
        await add("project",project,project,request,{
          ambiguous:conflict||!projectStates.has(project.properties.status),
          needsCitation:beforeClose===undefined && forwarded && !deferred && !answered
        });
      }
    }
    // A short answer can legitimately have no Work and no task, even
    // when an employee opened the case before the customer's follow-up.
    for(const row of incoming){
      const p=row.properties;
      if(!p.answer?.trim?.())continue;
      const sources=row.content.filter(explicit);
      if(roles.has(p.from))sources.push(row);
      for(const request of sources){
        if(entries.some(e=>e.request===request.id))continue;
        await add("inbox",row,undefined,request,{ambiguous:p.work!=null});
      }
    }
    // A reference may point directly into a different task or project.
    // Never follow it to authorize a send. Surface competing assignments
    // before choosing a local view, including on the terminal recheck.
    for(const [request,owners] of claims){
      const letter=letters.get(key(request))?.id;
      const named=new Set([...(assignments.get(request)??[]),...(assignments.get(letter)??[])]);
      for(const row of named) {
        if(owners.has(row.card) || owners.has(row.group))continue;
        if(row.scope==="project" && [...owners.values()].some(t=>t.group===row.card))continue;
        owners.set(row.card,{...row,request,letter});
      }
    }
    const visible=t=>beforeClose===undefined || t.card===beforeClose ||
      (parent && t.group===parent) || t.request===beforeClose || t.letter===beforeClose;
    const reviewed=new Set(),results=[];
    for(const entry of entries){
      const {request}=entry,owners=claims.get(request);
      if(owners.size===1){if(visible(entry))results.push(entry);continue;}
      if(reviewed.has(request))continue;
      reviewed.add(request);
      const all=[...owners.values()].sort((a,b)=>a.card.localeCompare(b.card));
      const local=all.find(visible);
      if(!local)continue;
      // One read-only review per disputed request, even on a reversed
      // page order. Never pick an employee from the order of the rows.
      const conflicts=all.map(({scope,card})=>({scope,card}));
      results.push({scope:local.scope,card:local.card,request,kind:"check",conflicts});
    }
    return results;
  }
  function prepare(entry,beforeClose) {
    if(entry.kind==="check")return entry;
    const {scope,card,request,employee,material,kind}=entry;
    async function fresh(){
      const found=(await discover(beforeClose)).filter(t=>t.card===card&&t.request===request);
      return found.length===1 && found[0].stamp===entry.stamp ? found[0] : undefined;
    }
    // Only checks the two links on a current record. A failed transfer
    // can have the same links. The operator must verify actual delivery.
    async function matches(receipt,decision){
      if(!id(receipt)||!id(decision)||new Set([receipt,decision,request].map(key)).size!==3 ||
         (entry.result && key(decision)!==key(material)))return false;
      const now=await fresh();
      const note=now?.refs.find(b=>key(b.id)===key(receipt) && cites(b,decision));
      const outcome=now?.linked.find(b=>key(b.id)===key(decision));
      if(!note || !outcome)return false;
      const when=note.metadata?.createdAt;
      // Editing an old receipt cannot renew an obsolete delivery.
      if(when!=null && !Number.isFinite(Date.parse(when)))return false;
      return [now.origin,outcome].every(b=>{
        const change=b.metadata?.lastModifiedAt;
        return change==null || (when!=null && Date.parse(change)<=Date.parse(when));
      });
    }
    async function attempt(current,mode="preview") {
      check(typeof current==="function" && ["preview","attempt"].includes(mode));
      let before;
      return io.send({staff,employee,card,source:material,author:"Доставка поручений",
        text:"Сверь отправку в личный чат по просьбе "+request+". Если она не подтверждена, уточни у секретаря и передай через него только недостающий итог или причину паузы по разделу «Общение через Дота». Соблюдай ограничения на связь, показ и выпуск. Не повторяй работу."},
        async(job,owner)=>{
          if(job?.id!==card || owner?.id!==employee || job.type!=="collectionItem" ||
            !Array.isArray(job.content)||!job.content.every(t=>id(t?.id))||
            new Set(job.content.map(t=>key(t.id))).size!==job.content.length ||
            (material!==card&&!job.content.some(t=>t.id===material)))return false;
          const now=await fresh();
          if(!now || snapshot(header(job))!==snapshot(header(entry.job)))return false;
          const revision=snapshot(job);
          if(before!==undefined&&revision!==before)return false;
          before=revision;
          const {origin,project,references}=now;
          const verdict=await current({scope,job,owner,request:origin,project,material,references:[...references],
            ...(now.tasks?{tasks:now.tasks.map(t=>({...t}))}:{})});
          if(verdict?.open!==true || key(verdict.request)!==key(request) || key(verdict.material)!==key(material))return false;
          if(!references.length)return true;
          if(!Array.isArray(verdict.checked) || verdict.checked.length!==references.length)return false;
          const checked=new Set(verdict.checked.map(key));
          return references.every(x=>checked.has(key(x)));
        },mode);
    }
    const item={scope,card,request,employee,material,kind,references:[...entry.references],matches};
    if(entry.tasks)item.tasks=entry.tasks.map(t=>({...t}));
    return beforeClose===undefined?{...item,attempt}:item;
  }
  return async(options={})=>{
    check(options && typeof options==="object" && !Array.isArray(options) &&
      Object.keys(options).every(k=>k==="beforeClose" && id(options[k])));
    const {beforeClose}=options;
    return (await discover(beforeClose)).map(entry=>prepare(entry,beforeClose));
  };
})

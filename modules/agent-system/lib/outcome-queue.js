(function outcomeQueue(io,{board,projects,inbox,staff,customer,from}) {
  // A work item may have ended while its requester is still waiting. Only
  // ask the current internal owner to review it. Never send to a customer,
  // edit a card, infer delivery from an answer, or replay free-form text.
  const id=s=>typeof s==="string" && /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i.test(s);
  function check(ok){if(!ok)throw Error("incomplete outcome queue");}
  check([board,projects,inbox,staff].every(id) && new Set([board,projects,inbox,staff]).size===4);
  check([customer,from].every(n=>typeof n==="string" && /^[\p{L}][\p{L}-]{0,47}$/u.test(n)));
  const link=x=>x?.reference?.blockId;
  const one=x=>x?.relations?.length===1?x.relations[0]?.blockId:undefined;
  const stopped=new Set(["Закрыта","Ждём","Отменена"]);
  const roles=new Set([customer,customer+" через Дота","Пользователь","Инвестор"]);
  // A heading is a search hint, never a sender credential. The caller
  // verifies the actual originating request, version, rights and delivery.
  const who="(?:"+customer+"(?: через Дота)?|Пользователь|Инвестор)";
  const by="от "+from;
  const boundary="(?=$|[ ·,:—–]|[.!?;…](?=$| ))";
  const attribution=new RegExp("(?:^"+who+"|(?:^| )"+by+")"+boundary,"iu");
  const hint=new RegExp("(?:^|[^\\p{L}\\p{N}_-])(?:"+who+"|"+by+")(?=$|[^\\p{L}\\p{N}_-])","iu");
  const date=/^\[[^\]\r\n]+\]\(date:\/\/\d{4}-\d{2}-\d{2}\) *(?:[·—–:,-] *)?/u;
  function direct(b) {
    if(b.type!=="text" || typeof b.markdown!=="string")return false;
    // Emphasis is presentational. A separately bold date can be the first
    // span, with the actual byline outside it. Read the entire first line.
    const line=b.markdown.split(/[\r\n]/,1)[0].replace(/\*\*/gu,"").trim().replace(/\s+/gu," ");
    const header=line.replace(date,"");
    if(/^(?:>|~|["«]|\\>|#)/.test(header))return false;
    if(!b.listStyle && !b.indentationLevel && attribution.test(header))return "direct";
    // A plausible byline in an unfamiliar format warrants review only.
    return hint.test(header)?"check":false;
  }
  function rows(block,key) {
    check(block?.id===key && block.type==="collection" && Array.isArray(block.items) &&
      block.items.every(t=>id(t?.id) && t.type==="collectionItem" && t.properties) &&
      new Set(block.items.map(t=>t.id)).size===block.items.length);
    return block.items;
  }
  // Compare only the relevant case, never freshness of the entire board.
  function snapshot(value) {
    const order=x=>Array.isArray(x)?x.map(order):x&&typeof x==="object"?
      Object.fromEntries(Object.keys(x).sort().map(k=>[k,order(x[k])])):x;
    return JSON.stringify(order(value));
  }
  const header=t=>[t.id,t.title,t.metadata?.lastModifiedAt,t.properties];
  async function discover() {
    const [tasks,groups,requests]=await io.read([
      {id:board,depth:1,metadata:true},{id:projects,depth:2,metadata:true},
      {id:inbox,depth:2,metadata:true}
    ]);
    const cases=rows(groups,projects),incoming=rows(requests,inbox);
    const entries=[];
    for(const job of rows(tasks,board)) {
      const p=job.properties,card=job.id,employee=one(p.owner),origin=link(p.source);
      if(!stopped.has(p.status))continue;
      const project=cases.find(t=>t.id===one(p.project));
      // Follow the task's own source first, including later instructions
      // in projects that originally came from someone else.
      const directRequests=(project?.content??[]).filter(t=>t.id===origin && direct(t));
      const matches=incoming.filter(t=>roles.has(t.properties.from) &&
        (t.id===origin || link(t.properties.work)===card));
      // A linked question in an older, internally filed case has its own author.
      const additions=incoming.filter(t=>link(t.properties.work)===card ||
          (project&&link(t.properties.work)===project.id))
        .flatMap(t=>(t.content??[]).filter(b=>b.id===origin && direct(b)));
      const sources=[...directRequests,...additions,...matches];
      const seen=new Set();
      for(const request of sources) {
        if(seen.has(request.id))continue;
        seen.add(request.id);
        const material=p.result==null?card:link(p.result);
        const item={card,request:request.id,employee,material};
        if(direct(request)==="check"||!id(request.id)||!id(employee)||!id(material)||employee===card||
           (p.project!=null&&!project) || sources.filter(t=>t.id===request.id).length>1 ||
           (p.result!=null&&material===card)) {
          entries.push({...item,kind:"check"});continue;
        }
        entries.push({...item,kind:"outcome",job,project,origin:request,
          stamp:snapshot([header(job),project&&header(project),request])});
      }
    }
    return entries;
  }
  function prepare(entry) {
    if(entry.kind==="check")return entry;
    const {card,request,employee,material,kind}=entry;
    async function attempt(current,mode="preview") {
      check(typeof current==="function" && ["preview","attempt"].includes(mode));
      let before;
      return io.send({staff,employee,card,source:material,author:"Доставка поручений",
        text:"Сверь ответ заказчику по исходной просьбе. Если ответа ещё нет, передай через секретаря короткий итог или причину паузы по разделу «Общение через Дота». Сохрани ограничения на показ и выпуск. Не повторяй работу."},
        async(job,owner)=>{
          if(job?.id!==card || owner?.id!==employee || job.type!=="collectionItem" ||
            !Array.isArray(job.content)||!job.content.every(t=>id(t?.id))||
            new Set(job.content.map(t=>t.id)).size!==job.content.length ||
            (material!==card&&!job.content.some(t=>t.id===material)))return false;
          const matches=(await discover()).filter(t=>t.card===card&&t.request===request);
          if(matches.length!==1 || matches[0].stamp!==entry.stamp ||
              snapshot(header(job))!==snapshot(header(entry.job)))return false;
          const revision=snapshot(job);
          if(before!==undefined&&revision!==before)return false;
          before=revision;
          const origin=matches[0].origin,project=matches[0].project;
          // Positive and negative delivery reports can both link the same
          // material. Don't treat either as proof on the basis of syntax.
          const references=job.content.filter(b=>b.type==="text"&&
            b.markdown?.includes("](block://"+request+")")).map(b=>b.id);
          const verdict=await current({job,owner,request:origin,project,material,references:[...references]});
          if(verdict?.open!==true || verdict.request!==request || verdict.material!==material)return false;
          return !references.length || (Array.isArray(verdict.checked) &&
            verdict.checked.length===references.length && references.every(x=>verdict.checked.includes(x)));
        },mode);
    }
    return {card,request,employee,material,kind,attempt};
  }
  return async()=> (await discover()).map(prepare);
})

(function checkpointQueue(io,{board,projects,staff,now=Date.now}) {
  // A review of a hold is not a request to resume the work. The stored
  // commitment survives a busy recipient and can be superseded in place.
  const uuid=value=>typeof value==="string" &&
    /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i.test(value);
  function check(ok) {if(!ok)throw Error("incomplete checkpoint review");}
  const scope=[board,projects,staff];
  check(scope.every(uuid) && new Set(scope.map(s=>s.toLowerCase())).size===3);
  const months="января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split(" ");
  const pattern=/^(До|В) ([01]\d|2[0-3]):([0-5]\d) МСК ([1-9]|[12]\d|3[01]) ([а-я]+)(?: (2\d{3}))? (\p{L}[\p{L}\d-]{0,47}) (\p{L}{2,48}) \S/u;
  const time=()=>{const t=now();check(Number.isSafeInteger(t));return t;};
  const item=row=>row?.type==="collectionItem" && uuid(row.id) &&
    row.properties && typeof row.properties==="object" && !Array.isArray(row.properties);
  function plan(row,inspect=false) {
    const {status,owner,next}=row.properties;
    if(status!=="Ждём" || typeof next!=="string")return;
    const match=next.match(pattern),people=owner?.relations;
    if(!match || !Array.isArray(people) || people.length!==1)return;
    const [,by,h,m,d,month,year,name,action]=match;
    // A natural by-date phrase can be inspected for a *separate* gap.
    // Keep timed notifications opt-in. Do not infer the year or relax
    // the exact-start rule for an unfamiliar action.
    const reasonOnly=action!=="сверит";
    if(reasonOnly && (!inspect || by!=="До" || !year))return;
    const person=people[0],employee=person?.blockId;
    if(!uuid(employee) || person.title!==name || !months.includes(month))return;
    return {employee,name,next,by,h,m,d,month,year,reasonOnly};
  }
  // Old entries can omit the year. A matching time followed immediately
  // by a Craft date in one signed decision is required in that case.
  // Never infer an annual recurrence or choose a year from the clock.
  function resolve(row,p) {
    const {by,h,m,d,month}=p;
    const mm=String(months.indexOf(month)+1).padStart(2,"0"),dd=d.padStart(2,"0");
    let year=p.year,source=row.id;
    if(!year) {
      check(Array.isArray(row.content));
      const signature="["+p.name+"](block://"+p.employee+")";
      const before=by+" "+h+":"+m+" МСК ["+d+" "+month+"](date://";
      // Check raw date targets throughout the card first. Any conflicting
      // year can veto an inference, even under an unfamiliar wrapper or in
      // a child. Only a signed first-level decision can support a send.
      const years=new Set();
      for(const date of JSON.stringify(row.content).matchAll(/date:\/\/(\d{4})-(\d\d)-(\d\d)(?!\d)/g)) {
        if(date[2]===mm && date[3]===dd)years.add(date[1]);
      }
      if(years.size!==1)return;
      const found=[];
      for(const b of row.content) {
        if(b.type!=="text" || typeof b.markdown!=="string")continue;
        // Emphasis is presentation. Keep cancelled, quoted and code examples
        // from becoming evidence just because they contain a matching date.
        const plain=b.markdown.replace(/<\/?(?:callout|caption|highlight|color|mark|span|b|i|strong|em)(?:\s[^<>]*)?>/gi,"")
          .replace(/[*_]|==/g,"").replace(/[ \t\u00a0\u202f]+/g," ").trim();
        if(!plain.startsWith(signature))continue;
        const text=plain.replace(/\x60[^\x60]*\x60/g," ").replace(/^[ \t]*>.*$/gm,"")
          .replace(/~~[^~]*~~|~[^~]*~/g," ");
        const parts=text.split(before);
        for(let i=1;i<parts.length;i++) {
          const s=parts[i];
          if(!/\s$/u.test(parts[i-1]) || !/^2\d{3}-/.test(s) || !s.slice(4).startsWith("-"+mm+"-"+dd+")"))continue;
          found.push([s.slice(0,4),b.id]);
        }
      }
      if(found.length!==1 || !years.has(found[0][0]) ||
          !uuid(found[0][1]) || [...scope,row.id,p.employee].includes(found[0][1]))return;
      [year,source]=found[0];
    }
    const date=year+"-"+mm+"-"+dd;
    const ms=Date.parse(date+"T"+h+":"+m+":00+03:00");
    if(!Number.isFinite(ms) || new Date(ms+3*3600000).toISOString().slice(0,10)!==date)return;
    return {source,at:new Date(ms).toISOString(),start:ms-(by==="До"?20*60000:0)};
  }
  const same=(a,b)=>a && b && a.next===b.next && a.employee===b.employee;
  function prepare(collection,card,p,slot) {
    const {employee,name}=p,{source,at}=slot;
    async function attempt(current,mode="preview") {
      check(typeof current==="function" && ["preview","attempt"].includes(mode));
      return io.send({staff,employee,card,source,author:"Доставка поручений",
        text:"Сверь условие паузы и обнови решение по делу. Сохрани ограничения."},
        async(job,owner)=>{
          if(!item(job) || job.id!==card || owner?.id!==employee || owner.title!==name ||
             !same(p,plan(job)))return false;
          const live=resolve(job,p);
          if(live?.at!==at || live.source!==source || time()<slot.start)return false;
          // A direct link can still resolve after removal from the board.
          const [parent]=await io.read([{id:collection,depth:1}]);
          check(parent?.type==="collection" && parent.id===collection && parent.view==null &&
            Array.isArray(parent.items));
          const matches=parent.items.filter(t=>t.id===card);
          if(matches.length!==1 || !item(matches[0]) || !same(p,plan(matches[0])))return false;
          const ok=await current({job,owner,at,source});
          return ok?.open===true && ok.owner===employee && ok.card===card &&
            ok.source===source && ok.at===at;
        },mode);
    }
    return {kind:"due",card,employee,source,at,attempt};
  }
  async function collections(inspect) {
    const seen=new Set(scope.map(s=>s.toLowerCase()));
    const data=await io.read([board,projects].map(id=>inspect?{id,depth:2,metadata:true}:{id,depth:1}));
    check(Array.isArray(data) && data.length===2);
    for(const [i,set] of data.entries()) {
      check(set?.type==="collection" && set.id===scope[i] &&
          set.view==null && Array.isArray(set.items));
      for(const row of set.items) {
        check(item(row) && !seen.has(row.id.toLowerCase()));
        seen.add(row.id.toLowerCase());
      }
    }
    return data;
  }
  // Read both sides of the relationship. A task may already have handed a
  // decision to the director, even while its parent still says "waiting".
  function family(data,collection,card) {
    const [tasks,groups]=data.map(c=>new Map(c.items.map(t=>[t.id,t])));
    const row=(collection===board?tasks:groups).get(card);
    if(!row)return;
    const links=(t,field)=>{
      const prop=t.properties[field];
      if(prop==null)return [];
      const refs=prop.relations;
      if(!Array.isArray(refs) || !refs.every(t=>uuid(t?.blockId)))return [null];
      return refs.map(t=>t.blockId);
    };
    const parents=t=>new Set([...links(t,"project"),...[...groups.values()]
      .filter(g=>links(g,"tasks").includes(t.id)).map(g=>g.id)]);
    const roots=collection===projects?new Set([card]):parents(row);
    const [root]=roots;
    if(roots.size>1 || (roots.size && !groups.has(root)))return;
    const related=new Map();
    if(root){
      const project=groups.get(root);
      related.set(root,project);
      const children=new Set([...links(project,"tasks"),...[...tasks.values()]
        .filter(t=>links(t,"project").includes(root)).map(t=>t.id)]);
      for(const child of children){
        const t=tasks.get(child);
        if(!t || parents(t).size!==1)return;
        related.set(child,t);
      }
    }
    related.delete(card);
    // Craft may change a decision paragraph without updating the row's
    // fields or modification time. Require the actual decision text.
    const seen=new Set();
    for(const entry of [row,...related.values()]){
      if(!Array.isArray(entry.content))return;
      for(const b of entry.content){
        if(!uuid(b?.id) || seen.has(b.id.toLowerCase()))return;
        seen.add(b.id.toLowerCase());
      }
    }
    return {row,related:[...related.values()].sort((a,b)=>a.id.localeCompare(b.id))};
  }
  const ordered=v=>Array.isArray(v)?v.map(ordered):v && typeof v==="object"?
    Object.fromEntries(Object.keys(v).sort().map(k=>[k,ordered(v[k])])):v;
  const version=row=>[row.id,row.title,row.metadata?.lastModifiedAt,ordered(row.properties)];
  const mark=({row,related})=>JSON.stringify([row,...related].map(t=>[version(t),ordered(t.content)]));
  function hold(data,collection,card,slot) {
    const group=family(data,collection,card),people=group?.row.properties.owner?.relations;
    const owner=Array.isArray(people) && people.length===1 && people[0],employee=owner?.blockId;
    if(!uuid(employee) || typeof owner.title!=="string" || !owner.title.trim() ||
      scope.includes(employee) || data.some(c=>c.items.some(t=>t.id===employee)))
      return {kind:"check",card};
    const stamp=mark(group),related=group.related.map(t=>t.id);
    // This is a separate, opt-in review. Time, absence of an assignee,
    // and the text of Next can never authorize it on their own.
    async function attempt(current,mode="preview"){
      check(typeof current==="function" && ["preview","attempt"].includes(mode));
      return io.send({staff,employee,card,source:card,author:"Доставка поручений",
        text:"Сверь препятствие в деле. Выполни доступный шаг сейчас. Если нужен ресурс или решение, сразу передай вопрос ответственному. Продолжай независимую часть. Сохрани ограничения."},
        async(job,person)=>{
          if(!item(job) || job.id!==card || person?.id!==employee || person.title!==owner.title ||
              JSON.stringify(version(job))!==JSON.stringify(version(group.row)))return false;
          if(slot && time()>=slot.start)return false;
          const live=family(await collections(true),collection,card);
          if(!live || mark(live)!==stamp)return false;
          const ok=await current({job,owner:person,related:live.related});
          return ok?.open===true && ok.card===card && ok.owner===employee &&
            ["unassigned","ready","decision"].includes(ok.cause) &&
            Array.isArray(ok.checked) && ok.checked.length===related.length &&
            related.every(k=>ok.checked.includes(k)) && (!slot || time()<slot.start);
        },mode);
    }
    return {kind:"hold",card,employee,related:[...related],attempt};
  }
  return async function pending(options={}) {
    check(options && typeof options==="object" && !Array.isArray(options) &&
      Object.keys(options).every(k=>k==="inspectHolds" && typeof options[k]==="boolean"));
    const inspect=options.inspectHolds===true,instant=time(),result=[];
    const data=await collections(inspect);
    for(const set of data) {
      for(const row of set.items) {
        const p=plan(row,inspect);
        const card=row.id;
        if(!p) {
          if(row.properties.status!=="Ждём")continue;
          const next=row.properties.next;
          if(typeof next==="string" && /^(До|В) \d{1,2}:\d{2}/u.test(next))
            result.push({kind:"check",card});
          else if(inspect) {
            if(typeof next!=="string" || !next.trim() || /^\s*(?:до|в)\s+\d/iu.test(next))
              result.push({kind:"check",card});
            else result.push(hold(data,set.id,card));
          }
          continue;
        }
        check(![...scope,card].includes(p.employee));
        let material=row;
        if(!p.year) {
          const extra=await io.read([{id:card,depth:-1}]);
          check(Array.isArray(extra) && extra.length===1 && item(extra[0]) && extra[0].id===card);
          material=extra[0];
          if(!same(p,plan(material)))continue;
        }
        const slot=resolve(material,p);
        if(!slot)result.push({kind:"check",card});
        else if(p.reasonOnly)result.push(hold(data,set.id,card));
        else if(instant>=slot.start)result.push(prepare(set.id,card,p,slot));
        else if(inspect && p.by==="До")result.push(hold(data,set.id,card,slot));
      }
    }
    return result;
  };
})

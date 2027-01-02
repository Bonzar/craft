(function progressReview(io,{board,projects,stages}) {
  // Read only. These are questions for an independent reviewer, never
  // conclusions about a delay, a release, a person's availability or consent.
  const valid=s=>typeof s==="string" && /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i.test(s);
  const check=ok=>{if(!ok)throw Error("incomplete progress review");};
  const key=s=>s.toLowerCase();
  const scope=[board,projects,stages];
  check(scope.every(valid) && new Set(scope.map(key)).size===3);
  const collections=new Set(scope.map(key));
  const hold="Ждём", plan="В плане", running="В работе";
  const live=new Set(["Назначена",running,"На проверке","На решении"]);
  const states={
    task:new Set([...live,hold,plan,"Закрыта","Отменена"]),
    project:new Set(["Предложен",running,hold,"Завершён","Остановлен"]),
    stage:new Set([plan,running,hold,"Достигнут","Снят"])
  };
  const blank=s=>typeof s!=="string" || !s.trim();
  const status=row=>row.properties.status;
  const links=/\]\(block:\/\/([a-f0-9-]{36})\)/gi;
  return async function scan({requests=[],today}={}) {
    // Optional read-only matches from outcomeQueue. Never call attempt().
    // 'today' is the caller's business date, not the terminal's local time.
    check(Array.isArray(requests) && requests.every(r=>valid(r?.card)));
    const requested=new Set(),disputed=new Set();
    const date=d=>typeof d==="string" && /^\d{4}-\d{2}-\d{2}$/.test(d) &&
      Number.isFinite(Date.parse(d)) && new Date(d).toISOString().slice(0,10)===d;
    check(today===undefined || date(today));
    // A decision can sit in another project or even in a deferred task.
    // Do not filter by the action view or a row's last modification time.
    const data=await io.read(scope.map((id,i)=>({id,depth:i===2?1:2})));
    check(Array.isArray(data) && data.length===scope.length);
    const all=new Map(),index=new Map();
    const [tasks,groups,steps]=data.map((set,i)=>{
      const kind=["task","project","stage"][i];
      check(set?.id===scope[i] && set.type==="collection" && set.view==null &&
            Array.isArray(set.items));
      return set.items.map(row=>{
        check(row?.type==="collectionItem" && valid(row.id) && !collections.has(key(row.id)) && !all.has(key(row.id)) &&
          row.properties && typeof row.properties==="object" && !Array.isArray(row.properties));
        const node={id:row.id,kind,properties:row.properties,signals:new Set(),
          tasks:new Set(),stages:new Set(),mentions:[]};
        all.set(key(row.id),node);
        if(kind!=="stage") {
          check(Array.isArray(row.content));
          for(const b of row.content) {
            check(valid(b?.id) && !collections.has(key(b.id)) && !index.has(key(b.id)));
            index.set(key(b.id),{card:row.id,block:b});
          }
        }
        return node;
      });
    });
    const flag=(node,why)=>node.signals.add(why);
    function relations(n,name,single=false) {
      const field=n.properties[name];
      if(field==null)return [];
      const refs=field.relations;
      if(!Array.isArray(refs) || !refs.every(r=>valid(r?.blockId))) {
        flag(n,"links");return [];
      }
      const ids=refs.map(r=>key(r.blockId));
      if(new Set(ids).size!==ids.length || (single && ids.length>1))flag(n,"links");
      return ids;
    }
    // Inspect both sides. A one-way link is a reason to check both records,
    // never a reason to lose the work or count it as a valid assignment.
    function connect(parents,children,down,up,required) {
      const lower=new Map(children.map(t=>[key(t.id),relations(t,up,true)]));
      const upper=new Map(parents.map(t=>[key(t.id),relations(t,down)]));
      function join(a,b) {
        if(!upper.has(a)){flag(all.get(b),"links");return;}
        if(!lower.has(b)){flag(all.get(a),"links");return;}
        const parent=all.get(a),child=all.get(b);
        if(!upper.get(a).includes(b) || !lower.get(b).includes(a)){
          flag(parent,"links");flag(child,"links");
        }
        parent[down].add(child);
      }
      for(const [a,ids] of upper)for(const b of ids)join(a,b);
      for(const [b,ids] of lower) {
        if(required && ids.length!==1)flag(all.get(b),"links");
        for(const a of ids)join(a,b);
      }
      return lower;
    }
    const projectOf=connect(groups,tasks,"tasks","project",false);
    const parentOf=connect(groups,steps,"stages","project",true);
    const stageOf=connect(steps,tasks,"tasks","stage",false);
    for(const record of requests) {
      const {conflicts}=record;
      if(conflicts!==undefined)check(record.kind==="check" && Array.isArray(conflicts) && conflicts.length>1);
      for(const r of [record,...(conflicts??[])]) {
        check(valid(r?.card));
        const t=key(r.card),scope=r.scope??"task";
        if(scope==="inbox"){check(!all.has(t)&&!collections.has(t)&&!index.has(t));continue;}
        check(["task","project"].includes(scope) && all.get(t)?.kind===scope);
        requested.add(t);
        if(conflicts)disputed.add(t);
      }
    }
    for(const n of all.values()) {
      const s=status(n),p=n.properties;
      if(!states[n.kind].has(s))flag(n,"status");
      if(s===hold)flag(n,"waiting");
      if(s===hold || live.has(s) || s===plan) {
        if(s!==plan && relations(n,"owner",true).length!==1)flag(n,"owner");
        if(p.due!=null && (!date(p.due) || (today && p.due<=today)))flag(n,"due");
      }
      if(n.kind==="task") {
        const [project]=projectOf.get(key(n.id)),[stage]=stageOf.get(key(n.id));
        if(stage && (!project || parentOf.get(stage)?.[0]!==project))flag(n,"links");
        if((s==="Назначена" || s===running) && relations(n,"assignee",true).length!==1)flag(n,"assignee");
        if(s==="Назначена" || (s===running && !date(p.started)))flag(n,"start");
        if(s==="На проверке" && relations(n,"reviewer",true).length!==1)flag(n,"reviewer");
        if(s===plan && (p.assignee?.relations?.length || p.started || p.priority==="Высокий"))flag(n,"planned");
        const source=p.source?.reference?.blockId;
        const origin=valid(source) && index.get(key(source));
        if(disputed.has(key(n.id)) || ((s==="Закрыта" || s==="Отменена") && (requested.has(key(n.id)) ||
            (origin && all.get(key(origin.card)).kind==="project"))))flag(n,"scope");
        continue;
      }
      const work=[...n.tasks],active=work.some(t=>live.has(status(t)));
      const open=work.some(t=>live.has(status(t)) || status(t)===hold);
      if((s===running || s===hold) && !active)flag(n,"no-active-task");
      if(s==="Завершён" || s==="Достигнут" || requested.has(key(n.id)))flag(n,"scope");
      if((s===hold || s===plan) && active)flag(n,"active-during-hold");
      if(["Завершён","Достигнут","Остановлен","Снят"].includes(s) &&
          (open || [...n.stages].some(t=>[hold,running].includes(status(t)))))flag(n,"open-work");
      if((s===running || s===hold) && blank(n.kind==="stage"?p.outcome:p.goal))flag(n,"outcome");
    }
    // Build the complete index first. A decision may cite the result or
    // review paragraph before its containing task appears on a later page.
    // Resolve only actual children of these collections. Do not follow an
    // arbitrary outbound Result field or count a link within its own case.
    for(const {card,block} of index.values()) {
      check(!all.has(key(block.id)));
      if(block.type!=="text")continue;
      check(typeof block.markdown==="string");
      const targets=new Set();
      for(const m of block.markdown.matchAll(links)) {
        const ref=key(m[1]),parent=index.get(ref)?.card;
        const target=all.get(parent?key(parent):ref);
        if(target && target.id!==card)targets.add(target);
      }
      for(const n of targets) {
        n.mentions.push({card,block:block.id});
        if(n.kind==="task" && (live.has(status(n)) || status(n)===plan))flag(n,"cross-reference");
      }
    }
    // Return only in-scope handles. The reviewer must read current source
    // material, compare scope and verify a change before contacting anyone.
    return [...all.values()].filter(n=>n.signals.size).map(n=>({
      kind:n.kind,id:n.id,signals:[...n.signals],mentions:n.mentions,
      related:[...n.tasks,...n.stages].map(t=>t.id)
    }));
  };
})

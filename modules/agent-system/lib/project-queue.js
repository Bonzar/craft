(function projectQueue(io,{project,staff}) {
  // The assignment is the work itself. Rebuild on every pass. No record
  // of a previous send is needed, and a transport event never checks a box.
  const id=s=>typeof s==="string" && /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/.test(s);
  const check=ok=>{if(!ok) throw Error("incomplete project queue");};
  check(id(project) && id(staff) && project!==staff);
  const open=b=>b?.listStyle==="task" && b.taskInfo?.state==="todo" &&
    typeof b.markdown==="string" && /^\s*- \[ \] /.test(b.markdown);
  function children(parent) {
    const list=parent?.content;
    check(Array.isArray(list) && list.every(b=>id(b?.id)) && new Set(list.map(b=>b.id)).size===list.length);
    return list;
  }
  function tasks(root) {
    check(root?.id===project && root.type==="page");
    const jobs=[];
    let stage;
    for(const b of children(root)) {
      const level=b.indentationLevel??0;
      if(level<=1)stage=level===1 && b.type==="page" && open(b) &&
        / #этап$/.test(b.markdown)?b:undefined;
      if(stage && level===2 && b.type==="page" && open(b) &&
          / #задача(?:\/[^#\s/~]+)?$/.test(b.markdown) &&
          !/\/(?:готово|отменено)$/.test(b.markdown))jobs.push({stage,job:b});
    }
    return jobs;
  }
  const heading=(b,name)=>b.type==="text" && b.textStyle==="h2" &&
    !b.indentationLevel && b.markdown==="## "+name;
  function requests(stage,job) {
    if(job.type!=="page" || !open(job))return [];
    const body=children(job);
    const positions=name=>body.flatMap((b,i)=>heading(b,name)?[i]:[]);
    const start=positions("Описание"),end=positions("Заметки");
    if(body[0]?.type!=="text" || !body[0].markdown?.endsWith("](block://"+stage.id+")") ||
       start.length!==1 || end.length!==1 || start[0]>=end[0])return [];
    const result=[];
    for(const b of body.slice(start[0]+1,end[0])) {
      if(b.type!=="text" || b.indentationLevel || !open(b) || /[\r\n]/.test(b.markdown))continue;
      const match=b.markdown.match(/^- \[ \] \S[^\n\r]* · \[([\p{L}][\p{L}\p{N}-]{0,47})\]\(block:\/\/([a-f0-9-]+)\)$/u);
      if(!match || !id(match[2]))continue;
      const [,name,employee]=match;
      const ref="](block://"+b.id+")";
      // A delivery failure can reference the very request that needs a
      // retry. A link alone neither resolves the work nor permits a send.
      const links=body.filter(x=>x.id!==b.id && x.markdown?.includes(ref));
      result.push({employee,name,source:b.id,card:job.id,links:links.map(x=>x.id),
        stamp:JSON.stringify([stage.id,stage.markdown,job.markdown,job.metadata?.lastModifiedAt,
          b.markdown,b.metadata?.lastModifiedAt,links.map(x=>[x.id,x.markdown,x.metadata?.lastModifiedAt])])});
    }
    return result;
  }
  // Each call discovers work afresh. A trusted caller must inspect the
  // scope, source and outcome in current(job, person, source, references).
  // For a referenced request, return {open:true, checked:[...ids]} only
  // after inspecting each reference in the current job. Otherwise return
  // false. A simple true works only for an unreferenced request.
  // The sender's message is never reconstructed from
  // free-form document text. Only a fixed label and verified links travel.
  async function pending() {
    const [root]=await io.read([{id:project,depth:2,metadata:true}]);
    return tasks(root).flatMap(({stage,job})=>{
      if(!Array.isArray(job.content))return [{kind:"check",card:job.id}];
      return requests(stage,job).map(req=>prepare(stage,job,req));
    });
  }
  function prepare(stage,job,req) {
    const {card,source,employee,links}=req;
    const item={card,source,employee};
    async function attempt(current,mode="preview") {
      check(typeof current==="function" && ["preview","attempt","submit"].includes(mode));
      return io.send({staff,employee,card,source,author:"Доставка поручений",text:"Поручение по проекту"},
        async (fresh,person)=>{
          if(fresh?.id!==card || person?.id!==employee || person.title!==req.name)return false;
          const [parent]=await io.read([{id:project,depth:1,metadata:true}]);
          const live=tasks(parent).find(x=>x.job.id===card);
          if(!live || live.stage.id!==stage.id || live.job.markdown!==job.markdown ||
             live.job.metadata?.lastModifiedAt!==job.metadata?.lastModifiedAt)return false;
          const now=requests(live.stage,fresh).find(x=>x.source===source);
          if(!now || now.stamp!==req.stamp)return false;
          const decision=await current(fresh,person,source,[...links]);
          if(!links.length)return decision===true;
          const checked=decision?.checked;
          return decision?.open===true && Array.isArray(checked) &&
            checked.length===links.length && links.every(x=>checked.includes(x));
        },mode);
    }
    return links.length ? {...item,kind:"check",references:[...links],attempt} :
      {...item,kind:"assigned",attempt};
  }
  return pending;
})

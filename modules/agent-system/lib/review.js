(function makeReview(io, scope) {
  // Trusted inputs are supplied by the caller's own work context, never by a
  // message or a linked document. This is for an internal, reversible review.
  const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;
  const chat = /^\[Написать в рабочий чат\]\(https:\/\/chatgpt\.com\/local\/([0-9a-f-]{36})\)$/;
  const stamp = /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-]\d\d:\d\d)$/;
  const {board, staff, self, active:queue} = scope;
  const valid = s => typeof s === "string" && uuid.test(s);
  const plain = (s,n) => typeof s === "string" && s.length > 0 && s.length <= n &&
    s === s.trim() && !/[\p{C}\p{Zl}\p{Zp}'\\;]|:\/\/|^[-@]/u.test(s);
  // Reject a message the installed client cannot accept before updating the task.
  const message = s => plain(s,500) && !/www\.|^\/|[<>\[\]]|[^\S ]/iu.test(s);
  // Craft may reorder properties and refresh the displayed relation names.
  function canonical(x) {
    if (Array.isArray(x)) return x.map(canonical);
    if (x && typeof x === "object") {
      return Object.fromEntries(Object.keys(x).sort().map(k=>[k,canonical(x[k])]));
    }
    return x;
  }
  const same = (a,b) => JSON.stringify(canonical(a)) === JSON.stringify(canonical(b));
  const unique = list => list?.length === 1 ? list[0] : undefined;
  const relation = value => unique(value?.relations)?.blockId;
  const state = (kind,detail) => detail ? {kind,detail} : {kind};
  const updated = new Set(["status","result","version","reviewer","next"]);
  const untouched = p => Object.fromEntries(Object.entries(p).filter(([k])=>!updated.has(k)));

  function identify(people, key) {
    if (typeof key !== "string" || !key.trim()) return;
    const person=unique(people.filter(p=>valid(key) ? p.id===key : p.title===key));
    if (!person || person.type!=="collectionItem" || !valid(person.id) ||
        person.properties?.state!=="Работает" || person.properties.availability!=="Принимает задачи" ||
        people.filter(p=>p.id===person.id).length!==1) return;
    const links=p=>(p.content??[]).map(t=>t.markdown?.match(chat)?.[1]).filter(Boolean);
    const thread=unique(links(person));
    if (!valid(thread) || people.some(p=>p!==person && links(p).includes(thread))) return;
    return {employee:person.id,thread};
  }

  async function inspect(input) {
    const {task,reviewer,question,decisionBy}=input;
    // One batch. Only this case needs content, never the history of the board.
    const [job,team,index]=await io.read([
      {id:task,depth:-1,metadata:true},
      {id:staff,depth:2},
      {id:board,depth:1,metadata:true,view:queue}
    ]);
    if (job?.id!==task || job.type!=="collectionItem" ||
        index?.id!==board || index.type!=="collection" ||
        team?.id!==staff || team.type!=="collection" ||
        !Array.isArray(team.items) || !Array.isArray(index.items)) return state("incomplete");
    const revision=job.metadata?.lastModifiedAt;
    const row=unique(index.items.filter(b=>b.id===task));
    const p=job.properties;
    if (!row || row.type!=="collectionItem" || !p || !stamp.test(revision) ||
        !Number.isFinite(Date.parse(revision)) || index.view!==queue ||
        (queue===undefined && row.metadata?.lastModifiedAt!==revision) ||
        row.title!==job.title || !same(row.properties,p)) return state("changed","board");
    if (p.review || !["В работе","На проверке"].includes(p.status)) return state("moved");
    const people=team.items;
    const worker=identify(people,self), owner=identify(people,relation(p.owner));
    const peer=identify(people,reviewer);
    if (!worker || !owner || !peer || relation(p.assignee)!==self ||
        peer.employee===owner.employee || peer.employee===self ||
        (decisionBy!==undefined && identify(people,decisionBy)?.employee!==owner.employee) ||
        (p.reviewer && relation(p.reviewer)!==peer.employee)) return state("unavailable","roles");

    // Never infer the version from free text. One standalone, named result
    // at the end also prevents a repeat after an unlinked reply was posted.
    const selected=input.result ?? p.result?.reference?.blockId;
    const result=selected ?? unique(job.content?.filter(b=>b.type==="page"))?.id;
    if (!valid(result) || [task,board,staff,self].includes(result)) return state("changed","material");
    const page=unique(job.content?.filter(b=>b.id===result));
    if (!page || job.content.at(-1)!==page) return state("changed","material");
    const named=page.type==="page" && page.content?.length && plain(page.markdown,160);
    const written=(page.type==="text" && page.markdown?.trim()) ||
      (page.type==="code" && page.rawCode?.trim());
    const registered=p.result?.reference?.blockId===result && plain(p.result.title,160) &&
      plain(p.version,160);
    if (!named && !(registered && written)) return state("changed","material");
    if (selected===undefined && !/(?:^|\s)v\d+(?:\.\d+)*$/i.test(page.markdown))
      return state("changed","material");
    if (!registered && (p.result || (p.version && p.version!==page.markdown)))
      return state("changed","version");
    // A link caption is not necessarily the version. Keep both as supplied.
    const version=registered?p.version:page.markdown;
    const title=registered?p.result.title:version;
    const active=p.status==="На проверке";
    if (active) {
      const back=people.find(p=>p.id===peer.employee).properties.reviews?.relations;
      if (p.version!==version || !p.result || !p.reviewer || p.next!==question ||
          !Array.isArray(back) || back.filter(b=>b.blockId===task).length!==1)
        return state("changed","review");
    }
    // The opaque timestamp protects the route but is not proof of authorship.
    const context={worker,peer,owner,other:untouched(p),title:job.title,content:job.content};
    // The tie-breaker is meaningful only when the peer actually has a
    // request assigned to us. A busy client alone does not prove that.
    const reciprocal=index.items.find(b=>{
      const r=b.properties;
      return b.type==="collectionItem" && b.id!==task && valid(b.id) && r &&
        ((r.status==="На проверке" && !r.review && valid(r.result?.reference?.blockId) &&
          relation(r.reviewer)===self && relation(r.assignee)===peer.employee) ||
         (r.status==="Назначена" && relation(r.assignee)===self && relation(r.owner)===peer.employee));
    })?.id;
    return {kind:active?"assigned":"available",context,revision,reciprocal,
      patch:{board,task,reviewer:peer.employee,version,result:{title,blockId:result},next:question},
      route:{card:task,source:result,target:peer.thread,sender:worker.thread,owner:owner.thread,revision}};
  }

  async function savedRevision(first) {
    const p=first.patch;
    for (let pass=0; pass<2; pass++) {
      // No body, archive, chat history or entire roster on a successful save.
      const [job,person]=await io.read([
        {id:p.task,depth:0,metadata:true}, {id:p.reviewer,depth:0}
      ]);
      const row=job?.properties, revision=job?.metadata?.lastModifiedAt;
      if (!row || job.id!==p.task || job.type!=="collectionItem" ||
          person?.id!==p.reviewer || person.type!=="collectionItem" ||
          person.properties?.state!=="Работает" || person.properties.availability!=="Принимает задачи" ||
          row.status!=="На проверке" || row.version!==p.version || row.next!==p.next ||
          row.result?.reference?.blockId!==p.result.blockId || row.result.title!==p.result.title ||
          relation(row.reviewer)!==p.reviewer ||
          !same(untouched(row),first.context.other) || !stamp.test(revision) ||
          !Number.isFinite(Date.parse(revision))) return;
      const links=person.properties.reviews?.relations;
      if (Array.isArray(links) && links.filter(b=>b.blockId===p.task).length===1) return revision;
      // Reverse relations can lag. Never post another update to repair them.
      if (!pass) await io.delay(2);
    }
  }

  return async function review(input,mode="preview") {
    if (!["submit","preview"].includes(mode) || !input ||
        ![board,staff,self,input.task].every(valid) ||
        new Set([board,staff,self,input.task]).size!==4 ||
        (input.result!==undefined && !valid(input.result)) ||
        (queue!==undefined && !valid(queue)) ||
        !message(input.question) || !plain(input.reviewer,160)) return state("invalid");
    const first=await inspect(input);
    if (!first.context) return first;
    if (mode==="preview") return state("preview",first.kind);

    let current=first;
    if (first.kind==="available") {
      const saved=await io.save(first.patch);
      if (saved!=="ok" && saved!=="unknown") return state("stopped",saved);
      // Never apply the update twice, including after a lost response.
      const revision=await savedRevision(first);
      if (!revision) return state("unconfirmed","save");
      current={revision,route:{...first.route,revision}};
    }
    const unchanged=v=>v.kind==="assigned" && same(v.context,first.context) &&
      same(v.patch,first.patch) && v.revision===current.revision;
    let wait=5,repeat=false,stale;
    for (;;) {
      const route={...current.route,repeat};
      const status=await io.status(route);
      let outcome=status;
      if (status.kind==="ready") {
        if (!/^\d+\.[a-f0-9]{64}$/.test(status.snapshot)) return state("unconfirmed","snapshot");
        if (stale===status.snapshot) return state("stopped","unavailable");
        // Sending is the only effect after a fresh card and directory check.
        if (!unchanged(await inspect(input))) return state("changed","before-send");
        outcome=await io.write({...route,snapshot:status.snapshot,question:input.question});
      }
      if (outcome.kind==="deliver") return state("submitted");
      const recorded=outcome.kind==="recorded";
      if (recorded) {
        outcome=await io.outcome(route);
        if (outcome.kind==="accepted") return state("recorded");
        if (outcome.kind==="ready") outcome={kind:"unknown"};
        if (repeat && status.kind==="recorded" && outcome.kind!=="denied")
          return state("unconfirmed","assignment");
      }
      if (status.kind==="ready" && outcome.kind==="unavailable") {
        // Compare tickets with *identical* flags. Changing --repeat would
        // itself change the ticket without proving the route had moved.
        stale=status.snapshot;
      } else if (!["busy","busy yield","started","uncertain","unknown","not_sent"].includes(outcome.kind)) {
        return state("stopped",outcome.kind);
      }
      await io.delay(wait);
      wait=Math.min(60,wait*2);
      const fresh=await inspect(input);
      if (!unchanged(fresh)) return state("changed","before-retry");
      if (outcome.kind==="unavailable") continue;
      if (outcome.kind==="busy yield" && fresh.reciprocal)
        return state("pending",fresh.reciprocal);
      // A concurrent turn may already have started. Check just this
      // handover, never the recipient's conversation.
      const signal=await io.outcome(route);
      if (signal.kind==="accepted") return state("recorded");
      if (!["unknown","ready","started","uncertain","not_sent"].includes(signal.kind))
        return state("stopped",signal.kind);
      stale=undefined;
      repeat=true;
    }
  };
})

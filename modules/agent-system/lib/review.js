(function makeReview(io, scope) {
  // Trusted inputs are supplied by the caller's own work context, never by a
  // message or a linked document. This is for an internal, reversible review.
  const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;
  const chat = /^\[Написать в рабочий чат\]\(https:\/\/chatgpt\.com\/local\/([0-9a-fA-F-]{36})\)$/;
  const stamp = /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-]\d\d:\d\d)$/;
  const {board, staff, self, active:queue} = scope;
  const valid = s => typeof s === "string" && uuid.test(s);
  const plain = (s,n) => typeof s === "string" && s.length > 0 && s.length <= n &&
    s === s.trim() && !/[\p{C}\p{Zl}\p{Zp}'\\;]|:\/\/|^[-@]/u.test(s);
  // No command, external link or control character in the question.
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

  function identify(people, key) {
    if (typeof key !== "string" || !key.trim()) return;
    const person=unique(people.filter(p=>valid(key) ? p.id===key : p.title===key));
    if (!person || person.type!=="collectionItem" || !valid(person.id) ||
        person.properties?.state!=="Работает" || person.properties.availability!=="Принимает задачи" ||
        people.filter(p=>p.id===person.id).length!==1) return;
    const links=p=>(p.content??[]).map(t=>t.markdown?.match(chat)?.[1]?.toLowerCase()).filter(Boolean);
    const thread=unique(links(person));
    if (!valid(thread) || people.some(p=>p!==person && links(p).includes(thread))) return;
    return {employee:person.id,thread,name:person.title};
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
    if (p.review || p.status!=="На проверке") return state("moved");
    const people=team.items;
    const worker=identify(people,self), owner=identify(people,relation(p.owner));
    const peer=identify(people,reviewer);
    if (!worker || !owner || !peer || relation(p.assignee)!==self ||
        peer.employee===owner.employee || peer.employee===self ||
        (decisionBy!==undefined && identify(people,decisionBy)?.employee!==owner.employee) ||
        relation(p.reviewer)!==peer.employee) return state("unavailable","roles");

    if (!message(worker.name) || !message(worker.name+" · "+question))
      return state("invalid","sender");
    // An attachment or a free-form name can be a draft. Only the
    // published link and version can identify a reviewable result.
    const result=p.result?.reference?.blockId;
    const title=p.result?.title,version=p.version;
    if (!valid(result) || [task,board,staff,self].includes(result) ||
        !plain(title,160) || (input.result!==undefined && input.result!==result))
      return state("changed","material");
    if (!plain(version,160)) return state("changed","version");
    const page=unique(job.content?.filter(b=>b.id===result));
    if (!page) return state("changed","material");
    // Some editors insert a new result at the top. Never treat an edit to
    // a prior answer as older just because it appears below the new link.
    if (job.content.at(-1)!==page) {
      const start=page.metadata?.createdAt;
      if (!stamp.test(start) || !job.content.every(other=>{
        if (other===page) return true;
        const last=other.metadata?.lastModifiedAt;
        return stamp.test(last) && Date.parse(last)<Date.parse(start);
      })) return state("changed","material");
    }
    const named=page.type==="page" && page.content?.length && plain(page.markdown,160);
    const written=(page.type==="text" && page.markdown?.trim()) ||
      (page.type==="code" && page.rawCode?.trim());
    if (!named && !written) return state("changed","material");
    // Publication belongs to the case. The transport never writes
    // a question, changes an assignment or reopens a completed task.
    const back=people.find(p=>p.id===peer.employee).properties.reviews?.relations;
    const mirrored=Array.isArray(back) && back.filter(b=>b.blockId===task).length===1;
    const context={worker,peer,owner,properties:p,title:job.title,content:job.content};
    // Yield only when the peer actually has a
    // request assigned to us. A busy client alone does not prove that.
    const reciprocal=index.items.find(b=>{
      const r=b.properties;
      return b.type==="collectionItem" && b.id!==task && valid(b.id) && r &&
        ((r.status==="На проверке" && !r.review && valid(r.result?.reference?.blockId) &&
          relation(r.reviewer)===self && relation(r.assignee)===peer.employee) ||
         (r.status==="Назначена" && relation(r.assignee)===self && relation(r.owner)===peer.employee));
    })?.id;
    return {kind:mirrored?"assigned":"waiting",context,revision,reciprocal,
      route:{card:task,source:result,target:peer.thread,sender:worker.thread,owner:owner.thread,revision}};
  }

  return async function review(input,mode="preview") {
    if (!["submit","preview"].includes(mode) || !input ||
        ![board,staff,self,input.task].every(valid) ||
        new Set([board,staff,self,input.task]).size!==4 ||
        (input.result!==undefined && !valid(input.result)) ||
        (queue!==undefined && !valid(queue)) ||
        !message(input.question) || !plain(input.reviewer,160)) return state("invalid");
    const request={...input};
    const run=turn=>deliver(request,mode,turn);
    return mode==="submit" && typeof io.enqueue==="function" ? io.enqueue(request.reviewer,run) : run();
  };

  async function deliver(request,mode,turn) {
    let first=await inspect(request);
    // Craft mirrors a new reviewer into their queue asynchronously.
    // Re-read once without writing a second copy of the assignment.
    if (first.kind==="waiting") {
      if (mode==="preview") return state("unconfirmed","queue");
      const previous=first;
      await io.delay(2);
      first=await inspect(request);
      if (first.kind==="waiting") return state("unconfirmed","queue");
      if (first.kind!=="assigned" || !same(previous.context,first.context) ||
          previous.revision!==first.revision) return state("changed","queue");
    }
    if (!first.context) return first;
    if (mode==="preview") return state("preview",first.kind);

    const unchanged=v=>v.kind==="assigned" && same(v.context,first.context) &&
      v.revision===first.revision && same(v.route,first.route);
    if(turn) {
      const {employee,name}=first.context.peer;
      const position=await turn(employee,name);
      if(position==="denied")return state("stopped","denied");
      if(position==="changed" || (position==="waited" && !unchanged(await inspect(request))))return state("changed","queue");
    }
    let wait=5,previous;
    for (;;) {
      // Permission may take longer than the job. Check the live assignment
      // after admission to the local terminal but before giving it any input.
      const result=await io.write(
        {...first.route,version:first.context.properties.version,
         author:first.context.worker.name,question:request.question},
        previous,async()=>unchanged(await inspect(request)));
      if (result.kind==="accepted")
        return result.session===undefined ? state("submitted") : {kind:"submitted",session:result.session};
      if (result.kind==="changed") return state("changed","before-send");
      if (!["busy","disconnected","unknown"].includes(result.kind)) return state("stopped",result.kind);
      const retryAfter=result.retryAfter??0;
      if (!Number.isSafeInteger(retryAfter) || retryAfter<0 || !Number.isSafeInteger(retryAfter*1000))
        return state("unconfirmed","delay");
      const required=Math.max(wait,retryAfter);
      // The caller can surface its own outstanding cards while delivery is
      // pending. Do not substitute a different job or reuse the old snapshot.
      if (result.kind==="busy" && typeof io.onBusy==="function") await io.onBusy(request.task);
      const elapsed=await io.delay(required);
      if (elapsed!==undefined && (!Number.isSafeInteger(elapsed) || elapsed<required*1000))
        return state("unconfirmed","delay");
      const fresh=await inspect(request);
      if (!unchanged(fresh)) return state("changed","before-retry");
      if (result.kind==="busy" && fresh.reciprocal) return state("pending",fresh.reciprocal);
      previous={kind:result.kind,required,elapsed};
      if (retryAfter) Object.assign(previous,{backoff:wait,retryAfter});
      wait=Math.min(60,wait*2);
    }
  }
})

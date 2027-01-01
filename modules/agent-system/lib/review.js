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
    if (p.review || p.status!=="На проверке") return state("moved");
    const people=team.items;
    const worker=identify(people,self), owner=identify(people,relation(p.owner));
    const peer=identify(people,reviewer);
    if (!worker || !owner || !peer || relation(p.assignee)!==self ||
        peer.employee===owner.employee || peer.employee===self ||
        (decisionBy!==undefined && identify(people,decisionBy)?.employee!==owner.employee) ||
        relation(p.reviewer)!==peer.employee) return state("unavailable","roles");

    // An attachment or a free-form name can be a draft. Only the
    // published link and version can identify a reviewable result.
    const result=p.result?.reference?.blockId;
    const title=p.result?.title,version=p.version;
    if (!valid(result) || [task,board,staff,self].includes(result) ||
        !plain(title,160) || (input.result!==undefined && input.result!==result))
      return state("changed","material");
    if (!plain(version,160)) return state("changed","version");
    const page=unique(job.content?.filter(b=>b.id===result));
    if (!page || job.content.at(-1)!==page) return state("changed","material");
    const named=page.type==="page" && page.content?.length && plain(page.markdown,160);
    const written=(page.type==="text" && page.markdown?.trim()) ||
      (page.type==="code" && page.rawCode?.trim());
    if (!named && !written) return state("changed","material");
    // Publication belongs to the case. The transport never writes
    // a question, changes an assignment or reopens a completed task.
    const back=people.find(p=>p.id===peer.employee).properties.reviews?.relations;
    const mirrored=Array.isArray(back) && back.filter(b=>b.blockId===task).length===1;
    const context={worker,peer,owner,properties:p,title:job.title,content:job.content};
    // The tie-breaker is meaningful only when the peer actually has a
    // request assigned to us. A busy client alone does not prove that.
    const reciprocal=index.items.find(b=>{
      const r=b.properties;
      return b.type==="collectionItem" && b.id!==task && valid(b.id) && r &&
        ((r.status==="На проверке" && !r.review && valid(r.result?.reference?.blockId) &&
          relation(r.reviewer)===self && relation(r.assignee)===peer.employee) ||
         (r.status==="Назначена" && relation(r.assignee)===self && relation(r.owner)===peer.employee));
    })?.id;
    return {kind:mirrored?"assigned":"waiting",context,revision,reciprocal,version,
      route:{card:task,source:result,target:peer.thread,sender:worker.thread,owner:owner.thread,revision}};
  }

  // A general journal receipt lacks a revision and can also predate
  // this request. Only retain admissions from this instance, by case.
  const admitted=new Map();
  return async function review(input,mode="preview") {
    if (!["submit","preview"].includes(mode) || !input ||
        ![board,staff,self,input.task].every(valid) ||
        new Set([board,staff,self,input.task]).size!==4 ||
        (input.result!==undefined && !valid(input.result)) ||
        (queue!==undefined && !valid(queue)) ||
        !message(input.question) || !plain(input.reviewer,160)) return state("invalid");
    const request={...input};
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
    const proof={question:request.question,route:first.route,context:first.context};
    const validTicket=t=>typeof t==="string" && /^\d+\.[a-f0-9]{64}$/.test(t);
    let wait=5,repeat=false,stale,reconciled=false,history;
    for (;;) {
      const route={...first.route,repeat};
      const status=await io.status(route,history);
      let outcome=status;
      if (status.kind==="ready") {
        if (!validTicket(status.snapshot)) return state("unconfirmed","snapshot");
        if (stale===status.snapshot) return state("stopped","unavailable");
        // Sending is the only effect after a fresh card and directory check.
        if (!unchanged(await inspect(request))) return state("changed","before-send");
        outcome=await io.write({...route,snapshot:status.snapshot,version:first.version,
          question:request.question},history);
      }
      if (outcome.kind==="deliver") {
        admitted.set(request.task,proof);
        return state("submitted");
      }
      const lostReceipt=status.kind==="ready" && outcome.kind==="disconnected" &&
        outcome.afterDeliver===true;
      const attempt=lostReceipt?"deliver":outcome.kind;
      if (outcome.kind==="recorded") {
        // A recorded T/C/S can predate this assignment or refer to a
        // discussion. Only reuse our own exact, successful submission.
        if (same(admitted.get(request.task),proof) &&
            unchanged(await inspect(request))) return state("recorded");
        outcome={kind:"unknown"};
        if (repeat && status.kind==="recorded") {
          // Even with --repeat a historical reviewer can still be behind a
          // different current route. Reconcile only the freshly verified
          // return. A recorded-only observation never submits a message.
          if (reconciled) return state("unconfirmed","assignment");
          const back={...route,repeat:false};
          const mark=await io.status(back);
          if (mark.kind==="recorded") {
            if (!validTicket(mark.snapshot)) return state("unconfirmed","snapshot");
            if (!unchanged(await inspect(request))) return state("changed","before-return");
            const signal=await io.outcome(back);
            if (!["unknown","ready","started","uncertain","not_sent","accepted"].includes(signal.kind)) {
              if (signal.kind!=="disconnected") return state("stopped",signal.kind);
              outcome=signal;
            } else {
              if (!unchanged(await inspect(request))) return state("changed","before-return");
              outcome=await io.observe({...back,snapshot:mark.snapshot});
              if (outcome.kind==="recorded") {
                reconciled=true;
                if (!unchanged(await inspect(request))) return state("changed","after-return");
                continue;
              }
            }
          } else if (mark.kind!=="ready") outcome=mark;
        }
      }
      if (status.kind==="ready" && outcome.kind==="unavailable") {
        // Compare tickets with *identical* flags. Changing --repeat would
        // itself change the ticket without proving the route had moved.
        stale=status.snapshot;
      } else if (!["busy","busy yield","started","uncertain","unknown","not_sent","disconnected"].includes(outcome.kind)) {
        return state("stopped",outcome.kind);
      }
      const required=wait;
      const elapsed=await io.delay(required);
      wait=Math.min(60,wait*2);
      if (elapsed!==undefined && (!Number.isSafeInteger(elapsed) || elapsed<required*1000))
        return state("unconfirmed","delay");
      const fresh=await inspect(request);
      if (!unchanged(fresh)) return state("changed","before-retry");
      if (outcome.kind==="unavailable") continue;
      if (outcome.kind==="busy yield" && fresh.reciprocal)
        return state("pending",fresh.reciprocal);
      // A denied attempt must stop even when the connection broke.
      // An unscoped accepted value cannot prove this review started.
      if (status.kind==="disconnected") continue;
      // A disconnected journal is a failed read, not permission for another
      // write. Preserve this attempt and its actual delay while retrying only
      // the read. A late response, reassignment or denial ends this request.
      // After an explicit deliver, the first delay was already a read retry.
      // Distinguish it from losing the connection during the write itself.
      let readFailures=Number(lostReceipt),readWait=0,signal;
      for (;;) {
        signal=await io.outcome(route);
        if (lostReceipt && signal.kind==="accepted") {
          // One reservation advances this card's epoch exactly once. A
          // later reservation, an old receipt or a discussion cannot prove
          // this attempt. Never ask for --repeat to check an acceptance.
          const mark=await io.status({...route,repeat:false});
          if (mark.kind==="recorded") {
            if (!validTicket(mark.snapshot)) return state("unconfirmed","snapshot");
            const epoch=t=>BigInt(t.split(".")[0]);
            if (epoch(mark.snapshot)===epoch(status.snapshot)+1n) {
              if (!unchanged(await inspect(request))) return state("changed","after-deliver");
              admitted.set(request.task,proof);
              return state("submitted");
            }
          } else if (mark.kind==="disconnected") signal=mark;
          else if (!["ready","busy","unknown","started","uncertain","not_sent"].includes(mark.kind))
            return state("stopped",mark.kind);
        }
        if (signal.kind!=="disconnected") break;
        const extra=await io.delay(wait);
        if (extra!==undefined && (!Number.isSafeInteger(extra) || extra<wait*1000))
          return state("unconfirmed","delay");
        readFailures++;
        readWait=extra===undefined || readWait===undefined ? undefined : readWait+extra;
        wait=Math.min(60,wait*2);
        if (!unchanged(await inspect(request))) return state("changed","before-retry");
      }
      if (!["unknown","ready","started","uncertain","not_sent","accepted"].includes(signal.kind))
        return state("stopped",signal.kind);
      stale=undefined;
      // Each explanation belongs to this invocation only. No card text or
      // caller-supplied override is an authority for a retry.
      history={attempt,journal:signal.kind};
      if (elapsed!==undefined) Object.assign(history,{required,elapsed});
      if (readFailures) {
        history.readFailures=readFailures;
        if (readWait!==0) history.readWait=readWait;
      }
      repeat=true;
    }
  };
})

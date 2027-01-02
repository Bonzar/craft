(function workQueue(io,{board,active,self,office,rule}) {
  // A read-only shortlist. No message, claim, acknowledgement or write.
  const id=s=>typeof s==="string" && /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i.test(s);
  function check(ok,why="incomplete queue") {if(!ok) throw Error(why);}
  const link=v=>v?.reference?.blockId;
  const relation=v=>v?.relations?.length===1?v.relations[0]?.blockId:undefined;
  const bodyText=b=>b.type==="text" && typeof b.markdown==="string" ?
    b.markdown.replace(/\x60[^\x60]*\x60/g,"").replace(/^\s*>.*$/gm,"").trim() : "";
  const has=(b,...ids)=>ids.every(n=>id(n) && bodyText(b).toLowerCase().includes("](block://"+n.toLowerCase()+")"));
  const start=b=>bodyText(b).replace(/^\[[^\]]+\]\(date:\/\/[^)]+\)\s*(?:·\s*)?/,"")
    .replace(/^\*{1,2}/,"");
  const first=/^\[[^\]]+\]\(block:\/\/([a-f0-9-]+)\)/i;
  const signed=(b,by)=>start(b).match(first)?.[1].toLowerCase()===by.toLowerCase();
  function askedBy(b,owner) {
    if(signed(b,owner))return true;
    if(!signed(b,rule))return false;
    // The usual question starts with the routing rule, then the owner.
    const tail=start(b).replace(first,"").replace(/^[* \t·—–:-]+/u,"");
    return tail.match(first)?.[1].toLowerCase()===owner.toLowerCase();
  }
  const isItem=b=>b?.type==="collectionItem" && id(b.id) && !!b.properties;
  const seen=[board,active,self,office,rule];
  check(seen.every(id) && new Set(seen).size===seen.length,"invalid scope");

  function inspect(row,job,head) {
    const task=row.id,p=row.properties,now=job?.properties;
    const choose=(kind,source)=>source?{task,kind,source}:{task,kind};
    const owner=relation(p.owner),reviewer=relation(p.reviewer),result=link(p.result);
    check(isItem(job) && job.id===task && now.status===p.status && now.version===p.version &&
      relation(now.owner)===owner && relation(now.assignee)===relation(p.assignee) &&
      relation(now.reviewer)===reviewer && link(now.result)===result &&
      link(now.review)===link(p.review),"changed card");
    const body=job.content??[];
    check(Array.isArray(body) && body.every(b=>id(b.id)) &&
      new Set(body.map(b=>b.id)).size===body.length);
    if (!id(owner) || !id(result) || !body.some(b=>b.id===result) ||
        typeof p.version!=="string" || !p.version.trim()) return choose("check");

    if (p.status==="На решении") {
      // Both ordinary decisions and questions for a unit head use the
      // same status. A title, a mention or an assignee alone is insufficient.
      const questions=body.filter(b=>b.id!==result && has(b,rule,owner,head,result));
      if (questions.length) {
        // A task can require several decisions on the same result. Pair
        // each with its signed reply and the owner's action on that reply.
        // Never choose by position, time, or the latest writer.
        const remaining=[],replies=[];
        for(const question of questions) {
          if(!askedBy(question,owner))return choose("check");
          const responses=body.filter(b=>!questions.includes(b) && has(b,head,question.id));
          if (responses.length>1) return choose("check");
          const [reply]=responses;
          if (!reply) {
            remaining.push({by:head,kind:"question",source:question.id});
            continue;
          }
          // A single reply can answer A while only mentioning B. The
          // links do not establish which question was actually resolved.
          if (!signed(reply,head) || replies.includes(reply)) return choose("check");
          replies.push(reply);
        }
        const acted=new Set();
        for(const action of body.filter(b=>!questions.includes(b) && signed(b,owner))){
          const targets=replies.filter(r=>r!==action && has(action,r.id));
          if(targets.length>1)return choose("check");
          if(targets.length)acted.add(targets[0]);
        }
        for(const reply of replies)if(!acted.has(reply))
          remaining.push({by:owner,kind:"answer",source:reply.id});
        if (remaining.length>1) return choose("check");
        const [step]=remaining;
        return step?.by===self && choose(step.kind,step.source);
      }
      if (owner!==self) return;
      if (!p.review) return choose("decision",result);
    }
    const worker=relation(p.assignee);
    if (![worker,reviewer].every(id) || reviewer===worker || reviewer===owner) return choose("check");
    const reviews=body.filter(b=>b.id!==result && has(b,reviewer,result));
    if (reviews.length>1 || (p.review && (!id(link(p.review)) || reviews[0]?.id!==link(p.review))))
      return choose("check");
    if (reviews.length) {
      const [review]=reviews;
      if (!signed(review,reviewer)) return choose("check");
      if (body.some(b=>signed(b,owner) && has(b,review.id))) return;
      return self===owner && choose("decision",review.id);
    }
    return self===reviewer && choose("review",result);
  }

  async function pending(exclude) {
    if (exclude!==undefined) check(id(exclude),"invalid task");
    const [index,unit,person]=await io.read([
      {id:board,depth:1,view:active},{id:office,depth:0},{id:self,depth:0}
    ]);
    check(index?.id===board && index.type==="collection" && index.view===active &&
      Array.isArray(index.items) && index.items.every(isItem) &&
      new Set(index.items.map(r=>r.id)).size===index.items.length);
    check(isItem(person) && person.id===self && person.properties.state==="Работает","inactive");
    const head=link(unit?.properties?.head);
    check(isItem(unit) && unit.id===office && id(head),"missing head");
    const ready=new Map(),more=[];
    for(const row of index.items) {
      if (row.id===exclude) continue;
      const p=row.properties,task=row.id,mine=relation(p.owner)===self;
      if(["Назначена","В работе"].includes(p.status) && relation(p.assignee)===self)
        ready.set(task,{task,kind:p.status==="Назначена"?"assigned":"current"});
      if((p.status==="На проверке" && (mine || relation(p.reviewer)===self)) ||
         (p.status==="На решении" && (mine || self===head))) more.push(row);
    }
    // Read only the candidate cards. Keep the ordering of the active view.
    const batchSize=3; // review-tools.read accepts at most three commands per call.
    for(let i=0;i<more.length;i+=batchSize) {
      const batch=more.slice(i,i+batchSize);
      const details=await io.read(batch.map(b=>({id:b.id,depth:1})));
      check(details.length===batch.length);
      for(const [j,row] of batch.entries()) {
        const item=inspect(row,details[j],head);
        if(item) ready.set(row.id,item);
      }
    }
    return index.items.flatMap(b=>ready.has(b.id)?[ready.get(b.id)]:[]);
  }
  // An optional progress notification is not a delivery receipt. The
  // caller must still recheck the original card before every attempt.
  pending.report=async function report(exclude,emit) {
    check(typeof emit==="function","missing output");
    let items;
    try {items=await pending(exclude);}
    catch {return emit({kind:"queue-unavailable"});}
    if (items.length) return emit({kind:"queue",items});
  };
  return pending;
})

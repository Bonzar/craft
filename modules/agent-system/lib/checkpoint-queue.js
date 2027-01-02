(function checkpointQueue(io,{board,projects,staff,now=Date.now}) {
  // A review of a hold is not a request to resume the work. The stored
  // commitment survives a busy recipient and can be superseded in place.
  const uuid=value=>typeof value==="string" &&
    /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i.test(value);
  function check(ok) {if(!ok)throw Error("incomplete checkpoint review");}
  const scope=[board,projects,staff];
  check(scope.every(uuid) && new Set(scope.map(s=>s.toLowerCase())).size===3);
  const months="января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split(" ");
  const pattern=/^(До|В) ([01]\d|2[0-3]):([0-5]\d) МСК ([1-9]|[12]\d|3[01]) ([а-я]+)(?: (2\d{3}))? (\p{L}[\p{L}\d-]{0,47}) сверит \S/u;
  const time=()=>{const t=now();check(Number.isSafeInteger(t));return t;};
  const item=row=>row?.type==="collectionItem" && uuid(row.id) &&
    row.properties && typeof row.properties==="object" && !Array.isArray(row.properties);
  function plan(row) {
    const {status,owner,next}=row.properties;
    if(status!=="Ждём" || typeof next!=="string")return;
    const match=next.match(pattern),people=owner?.relations;
    if(!match || !Array.isArray(people) || people.length!==1)return;
    const [,by,h,m,d,month,year,name]=match;
    const person=people[0],employee=person?.blockId;
    if(!uuid(employee) || person.title!==name || !months.includes(month))return;
    return {employee,name,next,by,h,m,d,month,year};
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
  return async function pending() {
    const instant=time(),result=[],seen=new Set(scope.map(s=>s.toLowerCase()));
    const data=await io.read([board,projects].map(id=>({id,depth:1})));
    check(Array.isArray(data) && data.length===2);
    for(const [i,set] of data.entries()) {
      check(set?.type==="collection" && set.id===scope[i] &&
          set.view==null && Array.isArray(set.items));
      for(const row of set.items) {
        check(item(row) && !seen.has(row.id.toLowerCase()));
        seen.add(row.id.toLowerCase());
        const p=plan(row);
        const card=row.id;
        if(!p) {
          if(row.properties.status==="Ждём" && typeof row.properties.next==="string" &&
            /^(До|В) \d{1,2}:\d{2}/u.test(row.properties.next))result.push({kind:"check",card});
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
        else if(instant>=slot.start)result.push(prepare(set.id,card,p,slot));
      }
    }
    return result;
  };
})

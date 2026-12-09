// Reader enhancement for the pinned production client. No new transport or graph loads.
export function relationGroup(edge,id){
  const outgoing=edge.from_id===id, incoming=edge.to_id===id;
  if(outgoing===incoming)return 'Другие связи';
  if(['thought_basis','depends_on'].includes(edge.kind))
    return outgoing?'На чём основана эта мысль':'Что на неё опирается';
  if(edge.kind==='thought_question_origin')
    return outgoing?'Откуда возник вопрос':'Мысли, возникшие из этого вопроса';
  return 'Другие связи';
}

function installReaderRelations(){
  const cards=new WeakMap(), trails=new WeakMap();
  function element(tag,value){
    const e=document.createElement(tag);
    if(value!==undefined)e.textContent=value;
    return e;
  }
  function button(title,click){
    const b=element('button',title);
    b.type='button';
    b.addEventListener('click',click);
    return b;
  }
  const valid=(state)=>state.reader.pin===state.pin&&!state.pin.request.signal.aborted
    &&state.reader.intent===state.intent;
  function pump(state){
    if(!valid(state)||!state.details.open)return;
    while(state.active<3&&state.queue.length){
      const {id,label}=state.queue.shift();
      state.active++;
      if(!state.excerpts.has(id)){
        let response;
        try{response=state.load(id,state.pin.card.revision,state.pin.request.signal)}catch{response=null}
        const task=Promise.resolve(response).then(
          (card)=>card?.id===id&&card.revision===state.pin.card.revision&&card.text_offset===0
            &&typeof card.text==='string'&&card.text.trim()?card.text+(card.next_text_offset!=null?'…':''):null,
          ()=>null);
        state.excerpts.set(id,task);
      }
      state.excerpts.get(id).then((excerpt)=>{
        if(valid(state)&&excerpt)label.textContent=excerpt;
      }).finally(()=>{state.active--;pump(state)});
    }
  }
  function showNext(state){
    if(!valid(state)||!state.details.open)return;
    state.queue.push(...state.offered.splice(0,6));
    state.more.hidden=!state.offered.length;
    pump(state);
  }
  function append(reader,target,edges,load){
    let state=cards.get(target);
    if(!state){
      const details=element('details'), list=element('div');
      details.className='reader-relation-list';
      const more=button('Показать ещё тексты связей',()=>showNext(state));
      more.hidden=true;
      state={reader,pin:reader.pin,intent:reader.intent,details,list,more,load,groups:new Map(),
        excerpts:new Map(),seen:new Set(),queue:[],offered:[],active:0,opened:false};
      cards.set(target,state);
      details.append(element('summary','Название и текст связанных мыслей'),list,more);
      details.addEventListener('toggle',()=>{
        if(!details.open)return;
        if(!state.opened){state.opened=true;showNext(state)}
        else if(state.queue.length)pump(state);
        else if(state.more.hidden)showNext(state);
      });
      target.append(details);
    }
    const {id,revision}=state.pin.card;
    for(const edge of edges){
      if(state.seen.has(edge.id))continue;
      state.seen.add(edge.id);
      const name=releaseRelationGroup(edge,id);
      if(!state.groups.has(name)){
        const group=element('section'),rows=element('ul');
        group.append(element('h4',name),rows);
        state.list.append(group);
        state.groups.set(name,rows);
      }
      const row=element('li'), peer=edge.from_id===id?edge.to_id:edge.to_id===id?edge.from_id:null;
      if(peer&&peer!==id&&reader.sourceContext?.provider_id){
        const go=reader.nodeAction(peer);
        const label=button('Открыть связанную мысль',()=>{
          if(!valid(state))return;
          const provider=reader.sourceContext?.provider_id;
          const trail=trails.get(reader)??{rows:[]};
          trail.rows=[...trail.rows.slice(-19),{id,revision,provider,scroll:reader.scroll.scrollTop,relationsOpen:state.details.open}];
          trail.pending={id:peer,revision,provider};
          trails.set(reader,trail);
          go();
        });
        label.className='reader-relation-peer';
        row.append(label);
        state.offered.push({id:peer,label});
      }
      const relation=button('Показать связь',reader.edgeAction(edge.id));
      relation.className='reader-relation-detail';
      row.append(relation);
      state.groups.get(name).append(row);
    }
    if(state.details.open&&!state.opened){
      state.opened=true;
      showNext(state);
    }else if(state.opened)state.more.hidden=!state.offered.length;
  }
  function finish(reader,pin,compact){
    const card=pin.card, provider=reader.sourceContext?.provider_id;
    const trail=trails.get(reader);
    if(trail?.pending?.id===card.id&&trail.pending.revision===card.revision&&trail.pending.provider===provider){
      const {scroll,relationsOpen}=trail.pending;
      delete trail.pending;
      if(trail.rows.length)reader.content.prepend(button('Назад к предыдущей мысли',()=>{
        if(reader.pin!==pin)return;
        const previous=trail.rows.pop();
        if(!previous||previous.revision!==card.revision||previous.provider!==provider)return;
        trail.pending=previous;
        reader.nodeAction(previous.id)();
      }));
      if(relationsOpen){
        const details=reader.content.querySelector?.('.reader-relation-list');
        if(details)details.open=true;
      }
      if(scroll!==undefined)reader.scroll.scrollTop=scroll;
    }else trails.delete(reader);
    if(!compact)return;
    const points=Array.from(card.text);
    if(points.length<=240&&card.next_text_offset===null)return;
    const readout=element('div');
    readout.className='prose assertion-text';
    readout.append(element('p',points.slice(0,240).join('')+(points.length>240||card.next_text_offset!==null?'…':'')));
    const continuation=pin.body.nextElementSibling;
    const more=continuation?.classList.contains('continue-text')?continuation:null;
    const open=button('Читать целиком',()=>{
      readout.remove();
      pin.body.hidden=false;
      if(more)more.hidden=false;
      if(typeof matchMedia==='function'&&matchMedia('(max-width:600px)').matches)reader.root.classList.add('expanded');
      pin.body.tabIndex=-1;
      pin.body.focus();
    });
    readout.append(open);
    pin.body.before(readout);
    pin.body.hidden=true;
    if(more)more.hidden=true;
  }
  return {append,finish};
}

// Same-origin simple card links use the portable origin's closed grammar.
export function canonicalReaderUrl(url){
  const old=url.searchParams;
  const id=old.get('id'),view=old.get('view');
  if(old.get('mode')!=='current'||(view!==null&&view!=='kaeru'))return url;
  const keys=new Set(['kind','id','provider_id','mode','history','view','layout']);
  if([...old].some(([key])=>!keys.has(key)||old.getAll(key).length!==1)
      ||old.has('layout')&&old.get('layout')!=='connections')return url;
  const history=old.get('history'), connections=!view&&old.get('layout')==='connections';
  if(history!==null&&history!=='1')return url;
  if(!id&&!old.has('kind')&&history===null){
    url.search=view?'?view=kaeru':connections?'?layout=connections':'';
    return url;
  }
  if(old.get('kind')!=='node'||!/^thought-version:(?:[A-Za-z0-9_.~\-]|%[0-9A-F]{2}){1,2000}:[1-9][0-9]{0,15}$/.test(id))return url;
  const version=Number(id.slice(id.lastIndexOf(':')+1));
  if(!Number.isSafeInteger(version))return url;
  const params=new URLSearchParams({kind:'node',id,mode:'current'});
  if(history)params.set('history','1');
  if(connections)params.set('layout','connections');
  if(view)params.set('view','kaeru');
  url.search=params.toString();
  return url;
}

function once(input,from,to){
  if(input.split(from).length!==2)throw Error('Pinned reader relations seam changed');
  return input.replace(from,()=>to);
}
export function patchReaderRelations(script){
  script=once(script,'appendEdges(e,t){for(let n of t)e.append(Z(qd(n,this.currentId),this.edgeAction(n.id),`edge-link`))}',
    'appendEdges(e,t){releaseReaderRelations.append(this,e,t,(id,revision,signal)=>hd(pd(`/nodes/${encodeURIComponent(id)}`,{revision,offset:0,limit:240}),N,signal))}');
  script=once(script,'this.content.append(Q(`Текст закреплён за полученной версией · ${Me(e.time.recorded_at,`instant`)}`))}appendNodeTopics',
    'this.content.append(Q(`Текст закреплён за полученной версией · ${Me(e.time.recorded_at,`instant`)}`)),releaseReaderRelations.finish(this,s,releaseKaeruSelected)}appendNodeTopics');
  script=once(script,'Источник пока не предоставляет темы. Все утверждения показаны без подписей созвездий.',
    'На карте показаны мысли и связи между ними.');
  script=once(script,'утверждений · ${t} сфер','утверждений${t?` · ${t} групп`:``}');
  script=once(script,'if(n.append(X(`h3`,`Темы с этим утверждением`)),this.content.append(n),!t.length){n.append(Q(`Источник не включил это утверждение в темы.`));return}',
    'if(!t.length)return;n.append(X(`h3`,`Группы с этой мыслью`)),this.content.append(n);');
  script=once(script,'history.replaceState(null,``,n)}async openDeepLink',
    'history.replaceState(null,``,releaseCanonicalReaderUrl(n))}async openDeepLink');
  return 'const releaseCanonicalReaderUrl='+canonicalReaderUrl.toString()+';\nconst releaseRelationGroup='+relationGroup.toString()+';\nconst releaseReaderRelations=('+installReaderRelations.toString()+')();\n'+script;
}

export const readerRelationsCss=`
.reader-relation-list summary{cursor:pointer;color:var(--accent);padding:8px 0}
.reader-relation-list section{padding:6px 0}
.reader-relation-list h4{margin:10px 0 4px}
.reader-relation-list ul{list-style:none;padding:0;margin:0}
.reader-relation-list li{border-bottom:1px solid var(--line);padding:7px 0}
.reader-relation-peer,.reader-relation-detail{display:block;max-width:100%;text-align:left;overflow-wrap:anywhere}
.reader-relation-peer{width:100%;color:var(--accent);line-height:1.45;white-space:pre-wrap}
.reader-relation-detail{background:none;border:0;color:var(--muted);font-size:11px}
`;

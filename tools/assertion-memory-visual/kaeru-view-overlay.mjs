import {readFile} from 'node:fs/promises';

// Adapted from kaeru-viz/src/main.js, LamantinAI/kaeru v0.7.0
// a1e3bbe45b8257f17f4afa67406b1a4700d7bd10. MIT; see KAERU-LICENSE.txt.
export function kaeruSelected(search) {
  const values=new URLSearchParams(search).getAll('view');
  return values.length===1&&values[0]==='kaeru';
}

export function kaeruConnectedGroups(count,edges,ids){
  const parent=Int32Array.from({length:count},(_,i)=>i),rank=new Uint8Array(count);
  const find=i=>{while(parent[i]!==i){parent[i]=parent[parent[i]];i=parent[i];}return i;};
  // Only existing visible edge pairs, not every stored edge and not spatial proximity.
  // Ignore self-edges; disconnected singleton nodes stay in the surrounding field.
  for(let i=0;i+1<(edges?.length??0);i+=2){
    const a=edges[i],b=edges[i+1];
    if(!Number.isInteger(a)||!Number.isInteger(b)||a<0||b<0||a>=count||b>=count||a===b)continue;
    let x=find(a),y=find(b);
    if(x===y)continue;
    if(rank[x]<rank[y])[x,y]=[y,x];
    parent[y]=x;
    if(rank[x]===rank[y])rank[x]++;
  }
  const groups=new Map();
  // Start from endpoints to avoid 1 object per isolated record on large sparse graphs.
  const membership=new Uint8Array(count);
  for(let i=0;i+1<(edges?.length??0);i+=2){
    const a=edges[i],b=edges[i+1];
    if(!Number.isInteger(a)||!Number.isInteger(b)||a<0||b<0||a>=count||b>=count||a===b)continue;
    for(const node of [a,b]){
      if(membership[node])continue;
      membership[node]=1;
      const root=find(node), id=ids?.[node]??String(node).padStart(12,'0');
      const group=groups.get(root)??{id,members:[]};
      if(id<group.id)group.id=id;
      group.members.push(node); groups.set(root,group);
    }
  }
  return [...groups.values()];
}

export function kaeruConstellationPositions(source,themes,options,visibleEdges) {
  const count=source.length/3, positions=new Float32Array(source.length);
  // Kaeru's first-initiative convention; Base's real topics remain authoritative.
  const actual=themes.filter(group=>group.members.length);
  const groups=(actual.length?actual:kaeruConnectedGroups(count,visibleEdges,options?.ids))
    .sort((a,b)=>a.id<b.id?-1:a.id>b.id?1:0);
  const chosen=new Int32Array(count).fill(-1), sizes=new Uint32Array(groups.length);
  for(let k=0;k<groups.length;k++)for(const ordinal of groups[k].members){
    if(chosen[ordinal]===-1){chosen[ordinal]=k;sizes[k]++;}
  }
  const R=1050,average=count/Math.max(1,groups.length);
  // The upstream Fibonacci sphere and deterministic member spread; no synthetic edges.
  const centers=groups.map((_,i)=>{
    const y=groups.length>1?1-i/(groups.length-1)*2:0;
    const rad=Math.sqrt(Math.max(0,1-y*y)),theta=i*2.39996;
    return [Math.cos(theta)*rad*R,y*R*.82,Math.sin(theta)*rad*R];
  });
  const spread=groups.map((_,i)=>240*Math.min(2,Math.max(.7,Math.cbrt((sizes[i]||1)/average))));
  const previous=options?.previous;
  const retained=previous?.ids&&Array.isArray(options?.ids)&&previous.scope===options.scope&&previous.epoch===options.epoch
    ?new Map(previous.ids.flatMap((id,i)=>id===null?[]:[[id,i]])):null;
  function hash(str){let h=2166136261;for(let i=0;i<str.length;i++){h^=str.charCodeAt(i);h=Math.imul(h,16777619);}return h>>>0;}
  function rng(seed){let s=seed>>>0;return ()=>(s=(s*1664525+1013904223)>>>0)/4294967296;}
  for(let i=0;i<count;i++){
    const at=i*3,id=options?.ids?.[i],prior=id==null?undefined:retained?.get(id);
    if(prior!==undefined&&previous.positions.length>=prior*3+3){
      const priorAt=prior*3;
      const x=previous.positions[priorAt],y=previous.positions[priorAt+1],z=previous.positions[priorAt+2];
      if(Number.isFinite(x)&&Number.isFinite(y)&&Number.isFinite(z)){positions.set([x,y,z],at);continue;}
    }
    const r=rng(hash(id??(source[at]+','+source[at+1]+','+source[at+2]+':'+i)));
    const g=()=>(r()+r()+r()-1.5)*.9, k=chosen[i];
    const c=centers[k]??[0,0,0], radius=spread[k]??240;
    for(let axis=0;axis<3;axis++)positions[at+axis]=c[axis]+g()*radius;
  }
  if(options)options.result=positions;
  return positions;
}

const attribution=await readFile(new URL('KAERU-LICENSE.txt',import.meta.url),'utf8');
function once(script,anchor,replacement){
  if(script.split(anchor).length!==2)throw Error('Pinned Kaeru view seam changed');
  return script.replace(anchor,()=>replacement);
}
export function patchKaeruView(script) {
  script=once(script,'let l=this.graphMode===`connections`?t(e,r,await this.graphWirePlacement(e,i,placement)):dd(e,r,{history:n.selector.history,sessionId:n.selector.session_id})',
    'let l=releaseKaeruSelected?dd(e,r,{history:n.selector.history,sessionId:n.selector.session_id,kaeruPlacement:placement??{},kaeruVisibleEdges:e.visibleEdges}):this.graphMode===`connections`?t(e,r,await this.graphWirePlacement(e,i,placement)):dd(e,r,{history:n.selector.history,sessionId:n.selector.session_id})');
  script=once(script,'{individualMode:this.graphMode===`connections`,preserveCamera:!!placement&&c,',
    '{individualMode:!releaseKaeruSelected&&this.graphMode===`connections`,preserveCamera:!!placement&&c,');
  script=once(script,'u.reusedNodes||(u.coupledViews=be(f,a,d,n,r,l,i));let k=[];',
    'u.reusedNodes||(u.coupledViews=be(f,a,d,n,r,l,i));if(e.kaeruPlacement)f=releaseKaeruConstellationPositions(t,a,e.kaeruPlacement,e.kaeruVisibleEdges);let k=[];');
  script=once(script,'updateUrl(e,t){let n=new URL(location.href);n.search=``,',
    'updateUrl(e,t){let n=new URL(location.href);n.search=``,releaseKaeruSelected&&n.searchParams.set(`view`,`kaeru`),');
  // The current owner cache is single-slot. Never read or overwrite it from the alternate view.
  script=once(script,'const cache=this.releaseGraphCache??=ownerGraphCache(browserOwnerTopologyStore());',
    'const cache=releaseKaeruSelected?ownerGraphCache(null):(this.releaseGraphCache??=ownerGraphCache(browserOwnerTopologyStore()));');
  return '/*! Kaeru v0.7.0 constellation math; '+attribution.replaceAll('*/','* /')+'*/\n'+
    'const releaseKaeruSelected=('+kaeruSelected.toString()+')(location.search);\n'+
    'const kaeruConnectedGroups='+kaeruConnectedGroups.toString()+';\n'+
    'const releaseKaeruConstellationPositions='+kaeruConstellationPositions.toString()+';\n'+script;
}

import assert from 'node:assert/strict';
import {test} from 'node:test';
import {fileURLToPath} from 'node:url';
import {runInNewContext} from 'node:vm';
import {versionableBundle} from './bundle.mjs';
import {kaeruSelected,kaeruConstellationPositions,kaeruConnectedGroups} from './kaeru-view-overlay.mjs';

const root=fileURLToPath(new URL('.',import.meta.url));
test('view parameter is a single strict opt-in; placement uses canonical memberships and does not mutate inputs',()=>{
  for(const query of ['', '?view=K A E R U','?view=kaeru&view=kaeru','?other=kaeru','?view=other'])
    assert.equal(kaeruSelected(query),false);
  assert.equal(kaeruSelected('?id=one&view=kaeru'),true);
  const positions=Float32Array.from([1,2,3,4,5,6,7,8,9,40,50,60]);
  const copy=positions.slice();
  const themes=[{id:'z',members:[0,1]},{id:'a',members:[2,3]}];
  const ids=['a1','a2','b1','b2'], options={ids,scope:'same',epoch:'one'};
  const p=kaeruConstellationPositions(positions,themes,options);
  assert.deepEqual(p,kaeruConstellationPositions(positions,[...themes].reverse(),{...options}));
  assert.notDeepEqual(p,positions);
  assert.deepEqual(positions,copy);
  assert.ok(p[1]<0&&p[4]<0&&p[7]>0&&p[10]>0);
  assert.equal(options.result,p);
  const moved=kaeruConstellationPositions(positions,themes,{
    ids:[ids[2],ids[1],ids[0],'fresh'],scope:options.scope,epoch:options.epoch,
    previous:{...options,positions:p}
  });
  assert.deepEqual(moved.slice(0,3),p.slice(6,9));
  assert.deepEqual(moved.slice(6,9),p.slice(0,3));
  assert.notDeepEqual(moved.slice(9,12),p.slice(9,12));
});

test('packed presentGraph keeps stock render by default and delivers the same revision, topology and identity to Kaeru view',async()=>{
  const files=await versionableBundle(root);
  const name=Object.keys(files).find(name=>/^assets\/index-.*\.js$/.test(name));
  const js=files[name].toString();
  assert.ok(js.includes('MIT License'));
  assert.ok(js.includes('Copyright (c) 2026 LamantinAI / GrumpyChubbyCat'));
  assert.ok(js.includes('releaseKaeruSelected&&n.searchParams.set(`view`,`kaeru`)'));
  assert.ok(js.includes('releaseKaeruSelected?ownerGraphCache(null)'));
  assert.ok(js.includes('if(e.kaeruPlacement)f=releaseKaeruConstellationPositions(t,a,e.kaeruPlacement,e.kaeruVisibleEdges)'));
  const helpers=js.slice(js.indexOf('const releaseKaeruSelected='),js.indexOf('\n};\n',js.indexOf('const releaseKaeruConstellationPositions='))+4);
  const method=js.slice(js.indexOf('async presentGraph('),js.indexOf('failLoad(e){',js.indexOf('async presentGraph(')));
  const graph={positions:Float32Array.from([1,2,3,4,5,6]),flags:Uint32Array.of(0,0),edges:Uint32Array.of(0,1),visibleEdges:Uint32Array.of(0,1)};
  const topics={revision:'rev',topics:[{id:'base-topic'}]},manifest={revision:'rev',selector:{history:false,session_id:null}};
  async function render(search){
    const trace=[];
    const diag={low:[0,0,0],high:[1,1,1]};
    const box={layout:{bounds:diag},calibration:{},topics};
    const ctx={location:{search},URLSearchParams,Float32Array,DOMException,
      t:(graph,topics,positions)=>({...box,topics,graph:{...graph,positions}}),
      dd:(graph,topics,args)=>{
        trace.push(['scene-layout',!!args.kaeruPlacement]);
        assert.ok(args.kaeruPlacement);
        assert.equal(args.kaeruVisibleEdges,graph.visibleEdges);
        const positions=kaeruConstellationPositions(graph.positions,[],args.kaeruPlacement,args.kaeruVisibleEdges);
        return {...box,topics,graph:{...graph,positions}};
      }
    };
    const present=runInNewContext(helpers+';({'+method+'}).presentGraph',ctx);
    const owner={
      graphMode:'connections',selectedNodeId:'same-card',
      async graphWirePlacement(){trace.push(['stock-layout']);return graph.positions;},
      scene:{setGraph(decoded,m,t,w,reset,preserve,options){
        assert.equal(decoded.edges,graph.edges);
        assert.equal(m.revision,manifest.revision);
        assert.equal(t,topics);
        assert.equal(options.selectedNodeId,'same-card');
        assert.equal(options.isCurrent(),true);
        trace.push(['render',options.individualMode,Array.from(decoded.positions)]);
        return 1;
      }}
    };
    const worker={loadPatchedGraph(g,patch,h,t,revision){assert.equal(revision,'rev');assert.equal(t,topics);assert.equal(h,false);return g;}};
    const placement={ids:['one','two'],scope:'source',epoch:'one'};
    assert.equal(await present.call(owner,graph,manifest,topics,worker,false,()=>true,undefined,true,placement),1);
    return trace;
  }
  const control=await render('?view=default'),kaeru=await render('?view=kaeru');
  assert.deepEqual(control,[['stock-layout'],['render',true,[1,2,3,4,5,6]]]);
  assert.deepEqual(kaeru[0],['scene-layout',true]);
  assert.equal(kaeru[1][1],false);
  assert.notDeepEqual(kaeru[1][2],control[1][2]);
});

test('topic-free graphs separate actual visible connected groups and leave isolates ungrouped',()=>{
  const ids=['a','b','c','d','e','isolated'], edgePairs=Uint32Array.of(0,1,1,2,3,4);
  const groups=kaeruConnectedGroups(ids.length,edgePairs,ids);
  assert.deepEqual(groups,[{id:'a',members:[0,1,2]},{id:'d',members:[3,4]}]);
  const source=new Float32Array(ids.length*3),copy=edgePairs.slice();
  const layout=kaeruConstellationPositions(source,[],{ids},edgePairs);
  const control=kaeruConstellationPositions(source,[],{ids},Uint32Array.of());
  assert.notDeepEqual(layout,control);
  assert.ok(layout[1]>0&&layout[4]>0&&layout[7]>0);
  assert.ok(layout[10]<0&&layout[13]<0);
  assert.deepEqual(layout.slice(15),control.slice(15));
  assert.deepEqual(edgePairs,copy);
  // If genuine source topics exist, their membership, not connectivity, determines placement.
  const themes=[{id:'one',members:[0,4]}];
  assert.deepEqual(kaeruConstellationPositions(source,themes,{ids},edgePairs),
    kaeruConstellationPositions(source,themes,{ids},new Uint32Array()));
});

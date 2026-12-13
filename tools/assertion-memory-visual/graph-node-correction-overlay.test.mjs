import test from 'node:test';
import assert from 'node:assert/strict';
import {webcrypto} from 'node:crypto';
import {attachNodeCorrection} from './graph-node-correction-overlay.mjs';

if(!globalThis.crypto)globalThis.crypto=webcrypto;
test('trusted per-card capability only; stale message does not retry, success preserves identity',async()=>{
  function fixture({allowed=true,authenticated=true,conflict=true,history=false}={}){
    class Node{
      constructor(){this.children=[];this.handlers={};this.dataset={};this.isConnected=true;}
      append(...nodes){this.children.push(...nodes);}
      querySelector(){return null;}
      setAttribute(){}
      addEventListener(k,v){this.handlers[k]=v;}
    }
    const anchor=new Node, doc={getElementById:()=>anchor,createElement:()=>new Node};
    const manifest={revision:'rev',selector:{mode:'current',history}}, app={authenticated,csrf:'owner-csrf',manifest,selectedNodeId:'card'};
    const ids={thought_id:'thought',thought_version:7}, calls=[];
    attachNodeCorrection(app,{id:'card',revision:'rev',thought_ref:{thought_id:ids.thought_id,version:ids.thought_version},is_current:true,owner_can_correct:allowed},
      manifest,doc,async(path,init)=>{
        assert.equal(init.headers['X-CSRF-Token'],'owner-csrf');
        calls.push([path,init.method,JSON.parse(init.body)]);
        if(init.method==='POST')return {ok:true,json:async()=>({...ids,scope:'fixture',revision:'binding',
            correction_revision:0,prepare_ticket:'proof'})};
        return conflict?{status:409,ok:false,json:async()=>({error:'correction_changed',message:'Откройте карточку заново.'})}
          :{status:200,ok:true,json:async()=>({...ids,correction_revision:1})};
      });
    return {anchor,calls};
  }
  for(const denied of [{allowed:false},{authenticated:false},{history:true}])
    assert.equal(fixture(denied).anchor.children.length,0);
  for(const conflict of [true,false]){
    const {anchor,calls}=fixture({conflict}), [button,input,status]=anchor.children[0].children;
    assert.equal(button.textContent,'Исправить');
    await button.handlers.click();
    assert.deepEqual(calls[0][2],{thought_id:'thought'});
    input.value='Corrected fact.';
    await button.handlers.click();
    assert.equal(calls.length,2);
    assert.equal(calls[1][2].thought_version,7);
    assert.equal(button.hidden,true);
    await button.handlers.click();
    assert.equal(calls.length,2);
    assert.match(status.textContent,conflict?/Откройте карточку/:/ID и версия карточки не изменились/);
  }
});

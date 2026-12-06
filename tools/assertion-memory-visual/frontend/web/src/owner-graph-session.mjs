import {ownerGraphReconciler,readOwnerGraphWire,readOwnerGraphPoll} from './owner-graph-wire.mjs';

const FIRST_HELLO_MS=8000;
const INITIAL_STATE_IDLE_MS=15000;
const DATA_PROGRESS=new Set(['snapshot-start','snapshot-chunk','snapshot-end','delta']);

// One active data connection per graph view. The cached frame may paint as
// the request starts, but fresh frames are applied strictly after that paint.
export function openOwnerGraphSession({
  selector,scope=null,verifiedEpoch=null,cache,onCached,onSnapshot,onDelta,onReset,onState=()=>{},onDiagnostic=()=>{},onAttempt=()=>{},
  polling=false,visibility=globalThis.document,read=polling?readOwnerGraphPoll:readOwnerGraphWire,schedule=setTimeout,cancel=clearTimeout,
  startDeadline=setTimeout,clearDeadline=clearTimeout,now=()=>performance.now(),
}){
  let closed=false,attempt=null,timer=null,failures=0,accepted=null,attemptNumber=0;
  let resumeRejected=false,rendererUnavailable=false;
  let initialResolve,initialReject,initialSettled=false;
  const initial=new Promise((resolve,reject)=>{initialResolve=resolve;initialReject=reject});
  function finishInitial(error){
    if(initialSettled)return;
    initialSettled=true;
    if(error)initialReject(error);else initialResolve();
  }
  function current(signal){return !closed&&!signal.aborted;}
  async function saved(value,signal){
    if(!current(signal))return;
    accepted=value;resumeRejected=false;
    finishInitial();
    // Only authorized, fully accepted renderer state is eligible for storage.
    if(scope&&value.epoch===verifiedEpoch)await cache?.save(scope,value);
  }
  const foreground=()=>{if(!closed&&!rendererUnavailable&&polling&&visibility?.visibilityState!=='hidden'&&!attempt&&timer===null)void connect();};
  if(polling)visibility?.addEventListener('visibilitychange',foreground);
  function retry(){
    if(closed||timer!==null||polling&&visibility?.visibilityState==='hidden')return;
    const delay=Math.min(1000*2**Math.min(failures++,5),20_000);
    timer=schedule(()=>{timer=null;void connect();},delay);
  }
  async function connect(warm=null){
    if(closed||polling&&visibility?.visibilityState==='hidden'&&!warm)return;
    const ac=new AbortController();attempt=ac;const {signal}=ac;
    if(!polling||!accepted)onState(accepted||warm?'snapshot-connecting':'connecting');
    let rejectedApply=false,rejectedDelta=false,live=false,hello=false,expired=null;
    let phase='request';
    const started=now();
    const timing={attempt:++attemptNumber,headers_ms:null,first_frame_ms:null,hello_ms:null,finished_ms:null,outcome:null};
    const publish=()=>onAttempt({...timing});
    const stamp=(field)=>{if(timing[field]===null){timing[field]=Math.round(Math.max(0,now()-started));publish();}};
    const finishTiming=(outcome)=>{timing.outcome=outcome;stamp('finished_ms');};
    publish();
    const report=(next,failure=false)=>{phase=next;onDiagnostic(next,failure);};
    report('request');
    let deadline=null;
    const stopDeadline=()=>{if(deadline!==null){clearDeadline(deadline);deadline=null;}};
    const armDeadline=(outcome,ms)=>{
      stopDeadline();
      deadline=startDeadline(()=>{
        if(current(signal)&&!live){expired=outcome;ac.abort();}
      },ms);
    };
    armDeadline('hello-timeout',FIRST_HELLO_MS);
    signal.addEventListener('abort',stopDeadline,{once:true});
    const apply=async(action,value)=>{
      if(!current(signal))throw new DOMException('Closed','AbortError');
      try{return await action(value,signal);}
      catch(error){rejectedApply=true;throw error;}
    };
    const checkpoint=accepted||warm;
    const warmView=warm?Promise.resolve().then(()=>apply(onCached,warm)).then(value=>{
      if(current(signal)){accepted=value;finishInitial();}
    }):Promise.resolve();
    // Do not create an unhandled failure if no stream frames have arrived yet.
    void warmView.catch(()=>ac.abort());
    const reader=ownerGraphReconciler({
      checkpoint,
      onSnapshot:async value=>{
        report('baseline-accepted');
        await saved(await apply(onSnapshot,value),signal);
      },
      onDelta:async value=>{
        let rendered;
        try{rendered=await apply(onDelta,value);}
        catch(error){rejectedDelta=true;throw error;}
        await saved(rendered,signal);
      },
      onReset:async value=>{
        if(current(signal)){
          accepted=null;resumeRejected=false;live=false;
          if(deadline===null)armDeadline('initial-state-timeout',INITIAL_STATE_IDLE_MS);
          await apply(onReset,value);
          await cache?.clear();
          if(current(signal))onState('connecting');
        }
      },
      onCaughtUp:async value=>{
        if(current(signal)&&accepted){
          if(accepted.epoch!==value.epoch||accepted.revision!==value.revision)
            throw new Error('Accepted graph does not match caught-up stream');
          if(accepted.cursor!==value.cursor)await saved({...accepted,cursor:value.cursor},signal);
          if(current(signal)){live=true;stopDeadline();failures=0;report('caught-up');onState('live');}
        }
      },
      onHeartbeat:()=>{if(current(signal)&&live&&accepted&&reader.checkpoint())onState('live');},
    });
    try{
      // Keep the accepted checkpoint as a local epoch/cursor fence, even
      // when this connection must request a baseline rather than replay.
      await read({selector,checkpoint:resumeRejected?null:checkpoint,signal,onHeaders:()=>{if(current(signal)){stamp('headers_ms');report('headers');}},
        onFirstFrame:()=>{if(current(signal))stamp('first_frame_ms');},onBaseline:async value=>{await warmView;if(current(signal))await reader.acceptBaseline(value);},onEvent:async(name,value)=>{
        // The wire grammar validates again inside the reconciler. Stop the
        // network timer before waiting for a slow local warm paint.
        if(current(signal)&&name==='hello'&&value?.protocol==='graph-v1'&&
            typeof value.epoch==='string'&&/^[a-f0-9]{64}$/.test(value.epoch)){
          hello=true;armDeadline('initial-state-timeout',INITIAL_STATE_IDLE_MS);stamp('hello_ms');report('hello');
        }
        await warmView;
        if(current(signal)){
          await reader.accept(name,value);
          if(name==='snapshot-start')report('baseline-start');
          // Only validated graph progress keeps an unfinished startup alive.
          // Heartbeats show transport activity, not an installed graph.
          if(current(signal)&&!live&&DATA_PROGRESS.has(name))
            armDeadline('initial-state-timeout',INITIAL_STATE_IDLE_MS);
        }
      }});
      await warmView;
    }catch(error){
      if(closed)return;
      if(error?.status===401||error?.status===403){
        accepted=null;closed=true;visibility?.removeEventListener('visibilitychange',foreground);
        // Hide an already painted warm picture before asynchronous local I/O.
        finishTiming('authorization-rejected');report('authorization-rejected',true);onState('unauthorized');finishInitial(error);
        await cache?.clear();return;
      }
      if(rejectedApply&&error?.name==='OwnerGraphRendererUnavailable'){
        rendererUnavailable=true;
        finishTiming('renderer-unavailable');report('renderer-unavailable',true);
        onState(accepted?'snapshot-offline':'offline');finishInitial();
        return;
      }
      // A rejected cached picture/delta is never an unbounded replay loop.
      if(rejectedApply){
        report(phase==='baseline-accepted'?'baseline-render-failed':'render-failed',true);
        if(rejectedDelta&&accepted)resumeRejected=true;
        else if(!accepted){accepted=null;await cache?.clear();}
      }else if(!expired){report(hello?'stream-interrupted':'response-rejected',true);}
    }finally{
      stopDeadline();
      if(attempt===ac)attempt=null;
    }
    if(closed)return;
    if(polling&&live){
      finishTiming('poll-complete');
      if(visibility?.visibilityState!=='hidden')timer=schedule(()=>{timer=null;void connect();},2500);
      return;
    }
    if(expired)report(expired,true);
    else if(phase==='request'||phase==='headers')report('hello-missing',true);
    finishTiming(phase==='caught-up'?'stream-ended':phase);
    onState(accepted?'snapshot-offline':'offline');
    retry();
  }
  // An unavailable/mismatched checkpoint falls back cold on this same path.
  void (async()=>{
    const warm=scope&&typeof verifiedEpoch==='string'&&/^[a-f0-9]{64}$/.test(verifiedEpoch)?await cache?.take(scope):null;
    if(closed)return;
    if(warm?.epoch!==verifiedEpoch&&warm)void cache?.clear();
    // Authenticated session epoch is the fast local display fence, not stream
    // readiness. A newer hello/reset clears any warm paint immediately.
    void connect(warm?.epoch===verifiedEpoch?warm??null:null);
  })();
  return {initial,close(){
    if(closed)return;
    closed=true;if(polling)visibility?.removeEventListener('visibilitychange',foreground);attempt?.abort();if(timer!==null)cancel(timer);
    finishInitial();
  }};
}

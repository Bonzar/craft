export function attachNodeCorrection(app,card,manifest,doc=document,send=fetch){
  const anchor=doc.getElementById('reader');
  anchor?.querySelector('[data-owner-node-correction]')?.remove();
  const ref=card.thought_ref;
  if(!anchor||!app.authenticated||!app.csrf||card.owner_can_correct!==true||card.is_current!==true
     ||card.session_context_only===true||manifest?.selector?.mode!=='current'||manifest.selector.history!==false
     ||manifest.revision!==card.revision||typeof ref?.thought_id!=='string'||!Number.isSafeInteger(ref.version))return;
  const panel=doc.createElement('div');panel.dataset.ownerNodeCorrection='';
  const action=doc.createElement('button');action.type='button';action.textContent='Исправить';
  const input=doc.createElement('textarea');input.hidden=true;input.setAttribute('aria-label','Исправленный полный текст мысли');
  const status=doc.createElement('p');status.setAttribute('role','status');
  const path='/api/v1/processing/graph-nodes/correct';
  const current=()=>panel.isConnected&&app.authenticated&&app.manifest?.revision===manifest.revision
    &&app.manifest?.provider_id===manifest.provider_id&&app.selectedNodeId===card.id;
  let prepared=null,busy=false;
  action.addEventListener('click',async()=>{
    if(!current()||busy||action.hidden)return;
    if(prepared&&!input.value.trim()){status.textContent='Введите исправленный полный текст.';return;}
    const committing=prepared!==null;
    busy=true;action.disabled=true;
    try{
      const body=committing?{...prepared,request_id:globalThis.crypto.randomUUID(),changes:{text:input.value.trim()}}
        :{thought_id:ref.thought_id};
      if(committing)prepared=null;
      const response=await send(path+(committing?'':'/prepare'),{
        method:committing?'PUT':'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':app.csrf},
        credentials:'same-origin',redirect:'error',cache:'no-store',body:JSON.stringify(body)});
      const result=await response.json();
      if(!current())return;
      if(response.status===409&&result.error==='correction_changed'){
        input.hidden=true;action.hidden=true;
        status.textContent=typeof result.message==='string'?result.message:'Карточка изменилась. Откройте её заново перед исправлением.';
        return;
      }
      if(!response.ok||result.thought_id!==ref.thought_id||result.thought_version!==ref.version)
        throw Error('Исправление не подтверждено. Откройте карточку заново.');
      if(!committing){
        if(typeof result.prepare_ticket!=='string')throw Error('Подготовка исправления не подтверждена.');
        prepared=result;input.hidden=false;action.textContent='Сохранить исправление';
        status.textContent='Введите полный текст мысли после исправления. ID и версия не изменятся.';
        input.focus?.();
      }else{
        input.hidden=true;action.hidden=true;
        status.textContent='Исправлено. ID и версия карточки не изменились.';
      }
    }catch(error){
      if(current()){
        prepared=null;input.hidden=true;
        if(committing)action.hidden=true;
        status.textContent=committing?'Сохранение не подтверждено. Проверьте карточку перед новой попыткой.'
          :'Не удалось подготовить исправление. Откройте карточку заново.';
      }
    }finally{busy=false;action.disabled=false;}
  });
  panel.append(action,input,status);anchor.append(panel);
}

export function patchGraphNodeCorrection(script){
  const seam='session_context_only:d(s,false),text_revision:i';
  const mount='releaseAttachNodeRemoval(this,e,t)}async refreshSelectedStatus';
  for(const x of [seam,mount])if(script.split(x).length!==2)throw Error('Pinned correction renderer seam changed');
  return 'const releaseAttachNodeCorrection='+attachNodeCorrection.toString()+';\n'+script
    .replace(seam,'session_context_only:d(s,false),owner_can_correct:d(s,false),text_revision:i')
    .replace(mount,'releaseAttachNodeRemoval(this,e,t);releaseAttachNodeCorrection(this,e,t)}async refreshSelectedStatus');
}

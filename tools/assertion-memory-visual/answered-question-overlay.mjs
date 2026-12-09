// Apply the reader's answer question UI to the pinned production UI bundle.
function appendAnsweredQuestion(target,card){
  const questions=card.answered_questions;
  if(!Array.isArray(questions)||!questions.length)return;
  const heading=document.createElement('h3');
  heading.textContent='Отвечает на';
  const list=document.createElement('ul');
  for(const question of questions){
    const item=document.createElement('li');
    item.textContent=question;
    list.append(item);
  }
  target.append(heading,list);
}
function once(input,from,to){
  if(input.split(from).length!==2)throw Error('Pinned answered question seam changed');
  return input.replace(from,()=>to);
}
export function patchAnsweredQuestion(script){
  script=once(script,'text_revision:i,text:i,text_offset:o,text_total:o,next_text_offset:u(o),actor:',
    'text_revision:i,text:i,text_offset:o,text_total:o,next_text_offset:u(o),answered_questions:d(g,[]),actor:');
  script=once(script,'this.content.append(d),e.sources.length?',
    'this.content.append(d),releaseAppendAnsweredQuestion(this.content,e),e.sources.length?');
  return 'const releaseAppendAnsweredQuestion='+appendAnsweredQuestion.toString()+';\n'+script;
}

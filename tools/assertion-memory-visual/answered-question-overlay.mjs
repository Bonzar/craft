// Apply the reader's answer question UI to the pinned production UI bundle.
function appendAnsweredQuestion(target,card){
  const question=card.answered_question;
  if(typeof question!=='string'||!question.trim())return;
  const heading=document.createElement('h3');
  heading.textContent='Отвечает на';
  const text=document.createElement('p');
  text.textContent=question;
  target.append(heading,text);
}
function once(input,from,to){
  if(input.split(from).length!==2)throw Error('Pinned answered question seam changed');
  return input.replace(from,()=>to);
}
export function patchAnsweredQuestion(script){
  script=once(script,'text_revision:i,text:i,text_offset:o,text_total:o,next_text_offset:u(o),actor:',
    'text_revision:i,text:i,text_offset:o,text_total:o,next_text_offset:u(o),answered_question:d(_,null),actor:');
  script=once(script,'this.content.append(d),e.sources.length?',
    'this.content.append(d),releaseAppendAnsweredQuestion(this.content,e),e.sources.length?');
  return 'const releaseAppendAnsweredQuestion='+appendAnsweredQuestion.toString()+';\n'+script;
}

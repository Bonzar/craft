import assert from 'node:assert/strict';
import {test} from 'node:test';
import {fileURLToPath} from 'node:url';
import {runInNewContext} from 'node:vm';
import {versionableBundle} from './bundle.mjs';

test('ordinary release bundle lists exact answered questions, never generic applicability',async()=>{
  const files=await versionableBundle(fileURLToPath(new URL('.',import.meta.url)));
  const main=Object.keys(files).find(name=>/^assets\/index-.*\.js$/.test(name));
  const js=files[main].toString();
  const end=js.indexOf('\n};\n')+3;
  assert.ok(js.slice(0,end).startsWith('const releaseAppendAnsweredQuestion='));
  const append=runInNewContext(js.slice(0,end)+';releaseAppendAnsweredQuestion',{
    document:{createElement:tag=>({tag,append(...items){this.items??=[];this.items.push(...items);}})}
  });
  const questions=['Who is Jon?','<em>What does Jon do?</em>'];
  const added=[]; const target={append:(...nodes)=>added.push(...nodes)};
  append(target,{answered_questions:questions,questions:['Why did Jon lose his banking job?']});
  assert.equal(added[0].tag,'h3');
  assert.equal(added[0].textContent,'Отвечает на');
  assert.equal(added[1].tag,'ul');
  assert.deepEqual(added[1].items.map(({tag,textContent})=>({tag,textContent})),
    questions.map(textContent=>({tag:'li',textContent})));
  append(target,{answered_questions:[],questions});
  append(target,{questions,answered_question:questions[0]});
  assert.equal(added.length,2);
  assert.ok(js.includes('answered_questions:d(g,[])'));
  assert.ok(js.includes('releaseAppendAnsweredQuestion(this.content,e)'));
});

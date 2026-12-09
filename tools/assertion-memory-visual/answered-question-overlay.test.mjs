import assert from 'node:assert/strict';
import {test} from 'node:test';
import {fileURLToPath} from 'node:url';
import {runInNewContext} from 'node:vm';
import {versionableBundle} from './bundle.mjs';

test('ordinary release bundle renders only the native answered question as text',async()=>{
  const files=await versionableBundle(fileURLToPath(new URL('.',import.meta.url)));
  const main=Object.keys(files).find(name=>/^assets\/index-.*\.js$/.test(name));
  const js=files[main].toString();
  const end=js.indexOf('\n};\n')+3;
  assert.ok(js.slice(0,end).startsWith('const releaseAppendAnsweredQuestion='));
  const append=runInNewContext(js.slice(0,end)+';releaseAppendAnsweredQuestion',{
    document:{createElement:tag=>({tag})}
  });
  const answered={answered_question:'Who is Jon?',questions:['Who is Jon?','What did Jon plan to do after losing his banking job?']};
  const added=[]; const target={append:(...nodes)=>added.push(...nodes)};
  append(target,answered);
  assert.deepEqual(added,[{tag:'h3',textContent:'Отвечает на'},{tag:'p',textContent:'Who is Jon?'}]);
  append(target,{answered_question:null,questions:answered.questions});
  append(target,{questions:answered.questions});
  assert.equal(added.length,2);
  append(target,{answered_question:'<em>Who?</em>'});
  assert.equal(added.at(-1).textContent,'<em>Who?</em>');
  assert.ok(js.includes('answered_question:d(_,null)'));
  assert.ok(js.includes('releaseAppendAnsweredQuestion(this.content,e)'));
});

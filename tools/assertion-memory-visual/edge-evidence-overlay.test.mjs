import assert from 'node:assert/strict';
import {test} from 'node:test';
import {fileURLToPath} from 'node:url';
import {runInNewContext} from 'node:vm';
import {versionableBundle} from './bundle.mjs';

test('the release bundle applies existing Graph span fields to the edge reader', async () => {
  const bundle = await versionableBundle(fileURLToPath(new URL('.', import.meta.url)));
  const main = Object.keys(bundle).find(name => /^assets\/index-.*\.js$/.test(name));
  const script = bundle[main].toString();
  const start = script.indexOf('const releasePinnedEdge=');
  const end = script.indexOf('\n};\n', start) + 3;
  assert.ok(start >= 0 && end > start);
  const schemaStart = script.indexOf('re={parse(value){const edge=');
  const schemaEnd = script.indexOf('}},ie=p(', schemaStart) + 2;
  assert.ok(schemaStart >= 0 && schemaEnd > schemaStart);
  const parse = runInNewContext(script.slice(start, end) + '\nconst ' +
    script.slice(schemaStart, schemaEnd) + ';re.parse', {
    i:null, _:null, ne:null, g:null, d:() => null, p:() => ({parse: value => value}),
  });
  const missing = {status:'missing',quote:null,spans:[]};
  const from = {id:'answer',text:'Запасное место учтено.',fragment:missing};
  const to = {id:'thought-version:storage:1',text:'🔦 шкаф. Запасной шкаф.',fragment:missing};
  const edge = {from,to,target_span:{start:17,end:21}};
  const parsed = JSON.parse(JSON.stringify(parse(edge)));
  assert.deepEqual(parsed.from,from);
  assert.equal(parsed.to.id,to.id);
  assert.deepEqual(parsed.to.fragment,{quote:'шкаф',spans:[{start:17,end:21}],offset_unit:'unicode_codepoints',status:'exact'});
  assert.equal(parse({...edge,target_span:null}).to.fragment.status,'missing');
  assert.equal(parse({...edge,target_span:{start:17,end:23}}).to.fragment.status,'invalid');
});

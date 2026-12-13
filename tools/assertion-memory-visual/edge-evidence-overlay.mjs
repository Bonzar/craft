import {withPinnedEdgeFragments} from './frontend/web/src/edge-evidence.mjs';

export function patchEdgeEvidence(script) {
  const schema = 'p({id:i,revision:i,kind:i,condition:_,recorded_at:_,from:ne,to:ne,unknowns:d(g,[])})';
  const before = 're=' + schema;
  if (script.split(before).length !== 2) throw Error('Pinned edge evidence seam changed');
  const after = 're={parse(value){const edge=' + schema + '.parse(value);'
    + 'return releasePinnedEdge(edge,value.source_span,value.target_span)}}';
  return 'const releasePinnedEdge=' + withPinnedEdgeFragments.toString() + ';\n'
    + script.replace(before, () => after);
}

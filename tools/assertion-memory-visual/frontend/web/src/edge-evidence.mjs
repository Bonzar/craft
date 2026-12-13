/** Honor exact canonical coordinates when the Graph also supplies a fallback quote match. */
export function withPinnedEdgeFragments(edge, sourceSpan, targetSpan) {
  function endpointWithSpan(endpoint, span) {
    if (span == null) return endpoint;
    const characters = Array.from(endpoint.text);
    const {start, end} = span;
    const valid = Number.isSafeInteger(start) && Number.isSafeInteger(end)
      && 0 <= start && start < end && end <= characters.length;
    return {...endpoint, fragment: {
      quote: valid ? characters.slice(start, end).join('') : null,
      spans: valid ? [{start, end}] : [],
      offset_unit: 'unicode_codepoints',
      status: valid ? 'exact' : 'invalid',
    }};
  }
  return {...edge, from: endpointWithSpan(edge.from, sourceSpan), to: endpointWithSpan(edge.to, targetSpan)};
}

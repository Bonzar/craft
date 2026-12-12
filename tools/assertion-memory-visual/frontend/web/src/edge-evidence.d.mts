type Fragment = {
  quote: string | null;
  spans: {start: number; end: number}[];
  offset_unit: string;
  status: 'exact' | 'ambiguous' | 'missing' | 'invalid';
};
type Endpoint = {id: string; text: string; fragment: Fragment};
export function withPinnedEdgeFragments<T extends {from: Endpoint; to: Endpoint}>(
  edge: T, sourceSpan: unknown, targetSpan: unknown,
): Omit<T, 'from' | 'to'> & {from: Endpoint; to: Endpoint};

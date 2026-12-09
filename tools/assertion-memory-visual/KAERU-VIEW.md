# Experimental Kaeru constellation layout

Open the ordinary Visual URL with `?view=kaeru`. This opts in only on a page load
with exactly one such parameter. Remove it and reload to return to the default.
Deep links retain the parameter. Login, selected scope, graph/view revision,
canonical node and edge identities, cards, and all API routes stay under the
existing Base/Visual contract. No external hostname, Kaeru server, imported
snapshot, or fabricated graph links are used.

The geometry adapts the Fibonacci-sphere constellation arrangement and seeded
point spread from
[`LamantinAI/kaeru` v0.7.0](https://github.com/LamantinAI/kaeru/blob/a1e3bbe45b8257f17f4afa67406b1a4700d7bd10/kaeru-viz/src/main.js).
This specific upstream revision is MIT licensed; the notice is included in
the packed JavaScript and in [KAERU-LICENSE.txt](./KAERU-LICENSE.txt). The Kaeru
reader, board, replay, datasets, networking and branding are not part of this
adaptation. Base topics determine constellation membership; only actual Base
relations are drawn. When one point belongs to several topics, the first topic
by stable identity determines its placement without changing any membership.
If Base has no usable topics, placement groups connected components of the
visible relation graph. Isolated nodes stay in the surrounding field. These
visual groups do not create topics, modify cards, or add relations.

The role of the hook in the shipped entrypoint is geometry only. The existing
single-slot owner graph cache is not read or written by this mode. Previously
rendered IDs retain their positions within the same live scope and epoch; a
fresh view calculates its own layout. Like the ordinary renderer this requires
a browser with WebGL support.

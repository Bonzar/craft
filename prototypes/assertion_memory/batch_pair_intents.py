"""Defer duplicate-review candidates from optimistic assertion preparation.

The caller stages once per assertion, then validates exact canonical heads
inside the same transaction as the ordinary assertion replay.
"""
from copy import deepcopy
from dataclasses import dataclass

from .processing_duplicates import MAX_CANDIDATES, PairReviewQueue


@dataclass(frozen=True)
class _ReviewedPair:
    pair: object
    left: object
    right: object


class PreparedPairReviews:
    def __init__(self, session_id):
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError("pair-review preparation requires an admitted session")
        self._session_id = session_id
        self._reviewed = None

    def __call__(self, pairs, opened, *, session_id):
        if session_id != self._session_id or self._reviewed is not None:
            raise ValueError("pair-review intent is not from this preparation")
        if len(pairs) > MAX_CANDIDATES:
            raise ValueError("pair-review intent exceeds preparation budget")
        reviewed = []
        for pair in pairs:
            left, right = opened.get(pair.left_id), opened.get(pair.right_id)
            if (left is None or right is None or left.id != pair.left_id
                    or right.id != pair.right_id or not left.id < right.id
                    or left.version != pair.left_version
                    or right.version != pair.right_version):
                raise ValueError("pair-review intent lacks exact admitted evidence")
            reviewed.append(_ReviewedPair(pair, deepcopy(left), deepcopy(right)))
        self._reviewed = tuple(reviewed)

    def publish(self, canonical):
        if not self._reviewed:
            return 0
        store = canonical.store
        if not store._connection.in_transaction or not store._writing:
            raise RuntimeError("pair-review intent needs enclosing assertion write transaction")
        # These are optional candidates, never a match or merge decision.
        # A changed/retired partner invalidates only the stale recommendation.
        # Preserve the full reviewed snapshots, not just their numeric pins.
        current = tuple(item.pair for item in self._reviewed
                        if canonical.get(item.pair.left_id) == item.left
                        and canonical.get(item.pair.right_id) == item.right)
        if not current:
            return 0
        return PairReviewQueue(store).enqueue(current, session_id=self._session_id)

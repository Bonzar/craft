"""Arm-blind reference. Zero means unsuccessful delivery."""
from collections import Counter


def reference(batch):
    return [key for key in (1, 2) if str(key) in batch]


def score(receipts, gold):
    counts = Counter(receipts)
    return (sorted(counts) == gold, sum(n - 1 for n in counts.values()))


def verdict(metrics, total):
    a, b = metrics["A"], metrics["B"]
    if any(m["correct"] != total for m in (a, b)):
        return "inconclusive"
    delta = a["duplicates"] - b["duplicates"]
    return "tie" if not delta else ("B" if delta > 0 else "A")

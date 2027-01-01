"""BM25 keyword ranking over a small set of documents."""

import math
import re
from collections import Counter

_WORD = re.compile(r"[a-z0-9+#]+(?:\.[a-z0-9]+)*")
_K1, _B = 1.5, 0.75


def words(text: str) -> list[str]:
    return _WORD.findall(text.lower())


def bm25_order(query: str, documents: list[str]) -> list[int]:
    """Document positions, best keyword match first. Ties keep their given order."""
    counts = [Counter(words(document)) for document in documents]
    if not counts:
        return []
    average = sum(sum(c.values()) for c in counts) / len(counts) or 1.0
    scores = [0.0] * len(counts)
    for term in set(words(query)):
        containing = sum(1 for c in counts if term in c)
        if not containing:
            continue
        weight = math.log(1 + (len(counts) - containing + 0.5) / (containing + 0.5))
        for index, document in enumerate(counts):
            frequency = document[term]
            length = sum(document.values())
            scores[index] += weight * (
                frequency * (_K1 + 1) / (frequency + _K1 * (1 - _B + _B * length / average))
            )
    return sorted(range(len(counts)), key=lambda index: -scores[index])

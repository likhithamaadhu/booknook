"""Hybrid search: merge keyword and semantic results with Reciprocal Rank Fusion (RRF).

BM25 scores and cosine similarities live on different scales, so adding them is
meaningless. RRF ignores raw scores and uses only rank positions:

    score(book) = sum over result lists of  1 / (k + rank_in_that_list)

k = 60 is the constant from the original paper (Cormack et al., 2009). A book that is
near the top of BOTH lists wins; a book found by only one list still shows up.
"""
from __future__ import annotations

from typing import Sequence


def rrf(result_lists: Sequence[Sequence[tuple[int, float]]], k: int = 60,
        weights: Sequence[float] | None = None) -> list[tuple[int, float]]:
    weights = weights or [1.0] * len(result_lists)
    fused: dict[int, float] = {}
    for results, w in zip(result_lists, weights):
        for rank, (item_id, _score) in enumerate(results, start=1):
            fused[item_id] = fused.get(item_id, 0.0) + w / (k + rank)
    return sorted(fused.items(), key=lambda kv: -kv[1])


def hybrid_search(text: str, limit: int = 30, use_semantic: bool = True) -> list[tuple[int, float]]:
    from .keyword import keyword_search

    lists = [keyword_search(text, limit=limit * 2)]
    if use_semantic:
        try:
            from .semantic import semantic_search

            lists.append(semantic_search(text, limit=limit * 2))
        except Exception:  # model not installed / not downloaded yet: keyword-only still works
            pass
    # Keyword hits weigh a bit more: if you typed a title or a name, that should win.
    return rrf(lists, weights=[1.2, 1.0][: len(lists)])[:limit]

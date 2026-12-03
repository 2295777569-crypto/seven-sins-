"""混合检索融合纯函数: RRF 合并 + 重排池 (不依赖 torch, 可直接单测)。

items 约定: dict, 至少含唯一键 ``chunk_id``; 其余元数据 (path/section_path/
text/page/origin/score 等) 原样携带。``source`` 由融合函数写入。
"""
from __future__ import annotations

from typing import Any, Callable, Optional

RRF_K = 60


def rrf_merge(
    fts_items: list[dict[str, Any]],
    vec_items: list[dict[str, Any]],
    *,
    limit: Optional[int] = None,
) -> list[dict[str, Any]]:
    """RRF (k=60) 合并两条候选列表, 按融合分降序返回。

    同一 chunk 出现在两条列表时两个贡献相加; source: 出现在 FTS 列表 → 'fts',
    否则 'vector'。rank 从 0 起: score(d) = 1/(60 + rank + 1)。
    """
    merged: dict[int, dict[str, Any]] = {}

    def _add(item: dict[str, Any], rank: int, source: str) -> None:
        cid = int(item["chunk_id"])
        if cid in merged:
            merged[cid]["score"] += 1.0 / (RRF_K + rank + 1)
        else:
            merged[cid] = dict(item)
            merged[cid]["score"] = 1.0 / (RRF_K + rank + 1)
            merged[cid]["source"] = source
        # FTS 命中优先标记 (重叠 chunk 保持 fts)
        if source == "fts":
            merged[cid]["source"] = "fts"

    for rank, item in enumerate(fts_items):
        _add(item, rank, "fts")
    for rank, item in enumerate(vec_items):
        _add(item, rank, "vector")

    result = list(merged.values())
    result.sort(key=lambda d: d["score"], reverse=True)
    if limit is not None:
        result = result[:limit]
    return result


def rerank_pool(
    query: str,
    pool: list[dict[str, Any]],
    rerank_fn: Callable[[str, list[str]], list[float]],
) -> list[dict[str, Any]]:
    """对候选池调 rerank_fn(query, texts) 得到 sigmoid 分数, 写入
    ``rerank_score`` 后按降序重排。rerank_fn 抛异常时原样上抛 (由调用方降级)。"""
    texts = [str(item.get("text") or "") for item in pool]
    scores = rerank_fn(query, texts)
    if len(scores) != len(pool):
        raise ValueError("rerank_fn returned mismatched score count")
    for item, s in zip(pool, scores):
        item["rerank_score"] = float(s)
    pool.sort(key=lambda d: d["rerank_score"], reverse=True)
    return pool


__all__ = ["rrf_merge", "rerank_pool", "RRF_K"]

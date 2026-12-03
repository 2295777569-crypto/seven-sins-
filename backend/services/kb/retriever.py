"""KB 检索：FTS5 + 双预算 + 碎句 early-return + 子线程 watchdog。

`retrieve(...)` 是**同步**函数；调用方（pipeline/HTTP）需要 `await run_in_threadpool(retrieve, ...)`。
deadline_ms 作为**硬上限**：超时时用 `sqlite3.Connection.interrupt()` 打断查询，返回空。

混合检索（kb_hybrid_enabled + 模式在白名单内）: FTS 之后追加向量召回 + RRF/重排融合;
向量/重排任一步失败或超预算时静默降级为纯 FTS 结果。
"""
from __future__ import annotations

import re
import threading
import time
from typing import Optional

from core.config import get_config
from core.logger import get_logger

from ._tokenize import cjk_bigram_query_tokens
from .hybrid import rerank_pool, rrf_merge
from .indexer import _get_store
from .types import KBHit

_log = get_logger(__name__)

_NOISE_WORDS = (
    "嗯", "呃", "那个", "然后", "就是", "啊", "吧", "呢", "的话",
    "em", "uh", "um",
)
_MAX_QUERY_CHARS = 128

_HYBRID_FTS_N = 20
_HYBRID_VEC_N = 20
_RERANK_POOL_N = 20
_MIN_VEC_BUDGET_MS = 50


def reset() -> None:
    """测试辅助。retriever 目前无自己单例。"""
    return


def _normalize_query(query: str) -> str:
    q = (query or "").strip()
    if not q:
        return ""
    for w in _NOISE_WORDS:
        q = q.replace(w, " ")
    q = re.sub(r"\s+", " ", q).strip()
    if len(q) > _MAX_QUERY_CHARS:
        q = q[:_MAX_QUERY_CHARS]
    return q


def _should_early_return_asr(q: str, min_chars: int) -> bool:
    """ASR 模式：去掉空白和标点后有效字符不足就直接丢。"""
    sig = re.sub(r"[\s\W_]+", "", q, flags=re.UNICODE)
    return len(sig) < max(1, min_chars)


def _build_fts_expr(q: str) -> str:
    """query → FTS5 MATCH: CJK 走 bigram, 非 CJK 按空白切词, token 之间用 ``OR`` 连接。

    用 ``OR`` 而不是隐式 ``AND`` 是因为长 CJK query 的 bigram 数量很容易超过任何
    单个 chunk 同时包含的数量(例如 "持久化方式" 拆出 4 个 bigram, 文档里只有 3 个)
    AND 会导致整段 query 一个结果都查不到; OR 让 bm25 自动按命中数 + 词频排序,
    top_k 截断后效果更稳定。

    用 ``"..."`` 包住每个 token 避免 ``-`` / ``OR`` / ``NEAR`` 被当成运算符。
    """
    toks = cjk_bigram_query_tokens(q)
    if not toks:
        return ""
    safe: list[str] = []
    for t in toks:
        s = t.replace('"', '""').strip()
        if not s:
            continue
        # FTS5 不允许把纯标点/数字当成 phrase 主体, 但 unicode61 会把非字母数字当分隔符,
        # 这里再过一遍去除只剩标点的 token。
        if not any(ch.isalnum() or ord(ch) > 127 for ch in s):
            continue
        safe.append(f'"{s}"')
    return " OR ".join(safe)


def hybrid_applicable(mode: str = "manual_text") -> bool:
    """混合检索是否对该模式生效 (总开关 + 嵌入开关 + 模式白名单)。"""
    cfg = get_config()
    return (
        bool(getattr(cfg, "kb_hybrid_enabled", False))
        and bool(getattr(cfg, "kb_embedding_enabled", False))
        and mode in set(getattr(cfg, "kb_hybrid_modes", []) or [])
    )


def _top_vector_candidates(
    q: str,
    rows: list[dict],
    deadline_ms: int,
    t0: float,
) -> list[dict]:
    """向量召回: 组矩阵 → 嵌入查询 → 余弦 top-N。预算检查点在 torch 前后。"""
    from .embedding import encode_texts

    if not rows:
        return []
    if (time.monotonic() - t0) * 1000 >= deadline_ms:
        return []
    import numpy as np

    dims: dict[int, int] = {}
    for r in rows:
        d = int(r["dim"])
        dims[d] = dims.get(d, 0) + 1
    best_dim = max(dims, key=dims.get)
    use = [r for r in rows if int(r["dim"]) == best_dim]

    mat = np.frombuffer(
        b"".join(r["vec"] for r in use), dtype=np.float32
    ).reshape(len(use), best_dim)
    qv = np.asarray(encode_texts([q])[0], dtype=np.float32)
    if qv.shape[0] != best_dim:
        return []
    if (time.monotonic() - t0) * 1000 >= deadline_ms:
        return []

    sims = mat @ qv
    n = min(_HYBRID_VEC_N, len(sims))
    if n <= 0:
        return []
    idx = np.argpartition(-sims, n - 1)[:n]
    idx = idx[np.argsort(-sims[idx])]
    out: list[dict] = []
    for i in idx:
        r = use[int(i)]
        out.append(
            {
                **r,
                "chunk_id": int(r["id"]),
                "text": r["text"],
                "score": float(sims[int(i)]),
            }
        )
    return out


def retrieve(
    query: str,
    k: int = 4,
    deadline_ms: int = 150,
    *,
    mode: str = "manual_text",
    force: bool = False,
    path_prefix: Optional[str] = None,
    log_query: bool = True,
    record_recent: bool = True,
    info: Optional[dict] = None,
) -> list[KBHit]:
    """同步 FTS5 (+可选混合) 检索；deadline 到期立刻中断返回。

    ``force=True`` 时跳过 ``kb_enabled`` / ``kb_trigger_modes`` 这两道开关;
    专给手动测试面板 (`/api/kb/search`) 用 —— 用户既然在 Drawer 里点了搜索,
    就不该被「主流程总开关」拦住。pipeline 默认 ``force=False``,行为不变。

    ``path_prefix`` 把检索限制到指定目录（如介绍稿目录）；``log_query=False``
    与 ``record_recent=False`` 用于面试实时提示，避免把面试问题写进日志/历史。

    ``info`` 为可选输出参数, 混合检索时填入 {hybrid, reranked, fts_hits, vector_hits}。
    """
    cfg = get_config()
    if not force:
        if not getattr(cfg, "kb_enabled", False):
            return []
        if mode not in getattr(cfg, "kb_trigger_modes", []):
            return []

    q = _normalize_query(query)
    if not q:
        return []
    log_q = q if log_query else "<redacted>"
    if mode == "asr_realtime" and _should_early_return_asr(
        q, int(getattr(cfg, "kb_asr_min_query_chars", 6))
    ):
        return []

    hybrid = hybrid_applicable(mode)
    fts_expr = _build_fts_expr(q)
    if not fts_expr and not hybrid:
        return []

    try:
        store = _get_store()
    except Exception as e:  # pragma: no cover
        _log.warning("kb retriever 拿 store 失败: %s", e)
        return []

    hit_rows: list[dict] = []
    error: dict = {}
    fts_timed_out = False
    t0 = time.monotonic()
    elapsed_ms = 0

    if fts_expr:
        try:
            conn = store.open_connection()
        except Exception as e:  # pragma: no cover
            _log.warning("kb retriever 开连接失败: %s", e)
            conn = None
        if conn is not None:
            done = threading.Event()

            def _runner() -> None:
                try:
                    rows = store.fts_search(
                        fts_expr,
                        limit=max(k, _HYBRID_FTS_N) if hybrid else k,
                        interrupt_connection=conn,
                        path_prefix=path_prefix,
                    )
                    hit_rows.extend(rows)
                except Exception as e:
                    error["e"] = str(e)
                finally:
                    done.set()

            t = threading.Thread(target=_runner, name="kb-fts", daemon=True)
            t.start()
            if not done.wait(max(0.0, deadline_ms / 1000.0)):
                try:
                    conn.interrupt()
                except Exception:
                    pass
                done.wait(0.05)
            elapsed_ms = int((time.monotonic() - t0) * 1000)
            fts_timed_out = not hit_rows and elapsed_ms >= deadline_ms
            try:
                conn.close()
            except Exception:
                pass

    if error:
        _log.warning("kb retrieve error q=%r: %s", log_q, error.get("e"))

    fts_candidates: list[dict] = []
    vec_candidates: list[dict] = []
    reranked = False
    vector_ok = False

    if hit_rows:
        for r in hit_rows:
            fts_candidates.append(
                {
                    **r,
                    "chunk_id": int(r["chunk_id"]),
                    "score": float(r.get("score") or 0.0),
                }
            )

    if hybrid:
        remaining = deadline_ms - (time.monotonic() - t0) * 1000
        if remaining >= _MIN_VEC_BUDGET_MS:
            try:
                rows = store.get_chunk_vectors(path_prefix=path_prefix)
                vec_candidates = _top_vector_candidates(q, rows, deadline_ms, t0)
                vector_ok = True
            except Exception as e:
                _log.warning("kb vector search failed, fallback FTS: %s", e)
                vec_candidates = []

        if vector_ok:
            pool = rrf_merge(fts_candidates, vec_candidates, limit=_RERANK_POOL_N)
            if getattr(cfg, "kb_rerank_enabled", False) and pool:
                try:
                    if (time.monotonic() - t0) * 1000 < deadline_ms:
                        from .rerank import rerank_pairs

                        rerank_pool(q, pool, rerank_pairs)
                        reranked = True
                except Exception as e:
                    _log.warning("kb rerank failed, using RRF order: %s", e)
            final_pool = pool[:k]
        else:
            final_pool = []
    else:
        final_pool = []

    hits: list[KBHit] = []

    if hybrid and final_pool:
        for item in final_pool:
            hits.append(
                KBHit(
                    path=item["path"],
                    section_path=item.get("section_path") or "",
                    text=item["text"],
                    score=float(
                        item["rerank_score"]
                        if reranked and item.get("rerank_score") is not None
                        else item["score"]
                    ),
                    page=item.get("page"),
                    origin=item.get("origin") or "text",
                    source=item.get("source"),
                    rerank_score=item.get("rerank_score"),
                )
            )
    elif hit_rows:
        min_score = float(getattr(cfg, "kb_min_score", 0.0))
        for r in hit_rows:
            raw_score = float(r.get("score") or 0.0)
            # SQLite FTS5 bm25() 返回非正数，越接近 0 越相关；翻成正分给上层。
            pos = -raw_score if raw_score < 0 else raw_score
            if min_score > 0 and pos < min_score:
                continue
            hits.append(
                KBHit(
                    path=r["path"],
                    section_path=r.get("section_path") or "",
                    text=r["text"],
                    score=pos,
                    page=r.get("page"),
                    origin=r.get("origin") or "text",
                )
            )

    timed_out = fts_timed_out and not hits
    if timed_out:
        _log.info(
            "kb retrieve timeout q=%r mode=%s deadline=%dms elapsed=%dms",
            log_q, mode, deadline_ms, elapsed_ms,
        )
    else:
        _log.info(
            "kb retrieve q=%r mode=%s hits=%d latency=%dms hybrid=%s",
            log_q, mode, len(hits), elapsed_ms, hybrid,
        )

    if info is not None:
        info.update(
            {
                "hybrid": hybrid,
                "reranked": reranked,
                "fts_hits": len(fts_candidates),
                "vector_hits": len(vec_candidates),
            }
        )

    if record_recent:
        try:
            from .recent_hits import global_recent_hits

            global_recent_hits().push(
                {
                    "ts": time.time(),
                    "query": q,
                    "mode": mode,
                    "hit_count": len(hits),
                    "latency_ms": elapsed_ms,
                    "timed_out": timed_out,
                    "error": error.get("e"),
                    "top_section_paths": [h.section_path for h in hits[:3]],
                    "hybrid": hybrid,
                    "sources": [h.source for h in hits[:3]],
                }
            )
        except Exception:  # pragma: no cover
            pass

    return hits


__all__ = ["retrieve", "reset", "hybrid_applicable"]

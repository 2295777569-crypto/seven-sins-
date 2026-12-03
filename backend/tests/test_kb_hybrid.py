"""混合检索 (FTS5 + 向量 + 重排) 测试。

不加载真实模型: monkeypatch services.kb.embedding.encode_texts 与
services.kb.rerank.rerank_pairs, 用确定性假实现。
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import numpy as np
import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from services.kb.store import KBStore  # noqa: E402
from services.kb.types import Chunk  # noqa: E402

DIM = 8


def _vec(*ones: int) -> bytes:
    v = np.zeros(DIM, dtype=np.float32)
    for i in ones:
        v[i] = 1.0
    v = v / (np.linalg.norm(v) or 1.0)
    return v.astype(np.float32).tobytes()


def _fake_encode_builder(mapping: dict[str, list[float]], default: list[float]):
    def fake_encode(texts: list[str], **kwargs) -> np.ndarray:
        rows = []
        for t in texts:
            v = np.asarray(mapping.get(t, default), dtype=np.float32)
            rows.append(v)
        return np.vstack(rows)

    return fake_encode


# ---------------------------------------------------------------------------
# store: 向量 roundtrip + 级联删除
# ---------------------------------------------------------------------------


@pytest.fixture
def store():
    d = tempfile.mkdtemp()
    s = KBStore(db_path=str(Path(d) / "kb.sqlite"))
    s.init_schema()
    yield s
    import gc

    del s
    gc.collect()


def test_vec_roundtrip_and_cascade(store: KBStore):
    doc_id = store.upsert_doc("a.md", 1.0, 1, "markdown", "A")
    chunks = [
        Chunk(section_path="A > 1", text="hello", ord=0),
        Chunk(section_path="A > 2", text="world", ord=1),
    ]
    vectors = [_vec(0), _vec(1)]
    store.replace_chunks(doc_id, chunks, vectors=vectors, vec_dim=DIM)

    rows = store.get_chunk_vectors()
    assert len(rows) == 2
    assert all(int(r["dim"]) == DIM for r in rows)
    assert store.count_doc_vectors(doc_id) == 2
    s = store.stats()
    assert s["total_vectors"] == 2
    assert s["vector_dim"] == DIM

    # 字节 roundtrip
    for row, blob in zip(rows, vectors):
        arr = np.frombuffer(row["vec"], dtype=np.float32)
        assert np.allclose(arr, np.frombuffer(blob, dtype=np.float32))

    # 删除 doc → 向量级联删除
    store.delete_doc("a.md")
    assert store.get_chunk_vectors() == []
    assert store.count_doc_vectors(doc_id) == 0


def test_replace_chunks_without_vectors_writes_fts_only(store: KBStore):
    doc_id = store.upsert_doc("a.md", 1.0, 1, "markdown", "A")
    store.replace_chunks(doc_id, [Chunk("A > 1", "hello world", 0)])
    assert store.get_chunk_vectors() == []
    assert store.fts_search("hello", limit=5)
    assert store.stats()["total_vectors"] == 0


# ---------------------------------------------------------------------------
# hybrid.rrf_merge 单测
# ---------------------------------------------------------------------------


def test_rrf_merge_scores_and_sources():
    from services.kb.hybrid import rrf_merge

    fts = [
        {"chunk_id": 1, "text": "a"},
        {"chunk_id": 2, "text": "b"},
    ]
    vec = [
        {"chunk_id": 2, "text": "b"},
        {"chunk_id": 3, "text": "c"},
    ]
    merged = rrf_merge(fts, vec)
    # chunk2 双重贡献: 1/(60+1+1) + 1/(60+0+1); chunk1: 1/(60+0+1); chunk3: 1/(60+1+1)
    expected = {
        1: 1 / 61,
        2: 1 / 62 + 1 / 61,
        3: 1 / 62,
    }
    by_id = {m["chunk_id"]: m for m in merged}
    assert set(by_id) == {1, 2, 3}
    for cid, want in expected.items():
        assert by_id[cid]["score"] == pytest.approx(want)
    assert by_id[1]["source"] == "fts"
    assert by_id[2]["source"] == "fts"  # 重叠时 fts 优先
    assert by_id[3]["source"] == "vector"
    # 排序: chunk2 最高
    assert merged[0]["chunk_id"] == 2

    limited = rrf_merge(fts, vec, limit=1)
    assert len(limited) == 1


# ---------------------------------------------------------------------------
# retriever: 混合路径
# ---------------------------------------------------------------------------


@pytest.fixture
def hybrid_retriever(tmp_path, monkeypatch):
    from core import config as cfg_mod
    from services.kb import indexer, retriever
    import services.kb.embedding as emb_mod

    kb_dir = tmp_path / "kb"
    kb_dir.mkdir()
    (kb_dir / "redis.md").write_text(
        "# Redis\n\n## RDB\n\nRDB 是 Redis 快照持久化方式。\n\n## AOF\n\nAOF 追加日志。",
        encoding="utf-8",
    )

    cfg = cfg_mod.get_config()
    monkeypatch.setattr(cfg, "kb_dir", str(kb_dir), raising=False)
    monkeypatch.setattr(cfg, "kb_db_path", str(tmp_path / "kb.sqlite"), raising=False)
    monkeypatch.setattr(cfg, "kb_enabled", True, raising=False)
    monkeypatch.setattr(cfg, "kb_min_score", 0.0, raising=False)
    monkeypatch.setattr(cfg, "kb_trigger_modes", ["asr_realtime", "manual_text"], raising=False)
    monkeypatch.setattr(cfg, "kb_hybrid_enabled", True, raising=False)
    monkeypatch.setattr(cfg, "kb_embedding_enabled", True, raising=False)
    monkeypatch.setattr(cfg, "kb_hybrid_modes", ["manual_text"], raising=False)
    monkeypatch.setattr(cfg, "kb_rerank_enabled", False, raising=False)

    basis = {
        "RDB 是 Redis 快照持久化方式。": [1, 0, 0, 0, 0, 0, 0, 0],
        "AOF 追加日志。": [0, 1, 0, 0, 0, 0, 0, 0],
    }
    monkeypatch.setattr(
        emb_mod,
        "encode_texts",
        _fake_encode_builder(basis, default=[0, 0, 0, 0, 0, 0, 0, 1]),
    )

    indexer.reset()
    indexer.reindex()
    retriever.reset()
    yield retriever
    indexer.reset()


def test_hybrid_vector_hits_where_keywords_miss(hybrid_retriever):
    # "数据库写盘文件" 与两个 chunk 无任何 bigram 重叠 → FTS 空, 向量应命中 AOF chunk
    hits = hybrid_retriever.retrieve("数据库写盘文件", k=4, deadline_ms=3000)
    assert hits, "向量应补上关键词打不到的内容"
    assert all(h.source in ("fts", "vector") for h in hits)
    assert any("AOF" in h.text and h.source == "vector" for h in hits)


def test_hybrid_keyword_hit_still_works(hybrid_retriever):
    hits = hybrid_retriever.retrieve("RDB 快照", k=4, deadline_ms=3000)
    assert hits
    assert any("RDB" in h.text for h in hits)
    assert all(h.source in ("fts", "vector") for h in hits)


def test_hybrid_k_respected(hybrid_retriever):
    hits = hybrid_retriever.retrieve("Redis 持久化", k=1, deadline_ms=3000)
    assert len(hits) == 1


def test_hybrid_rerank_reorders_by_score(hybrid_retriever, monkeypatch):
    from core.config import get_config
    import services.kb.rerank as rk_mod

    monkeypatch.setattr(get_config(), "kb_rerank_enabled", True, raising=False)

    def fake_rerank(query: str, texts: list[str], **kwargs) -> list[float]:
        # 故意反转: 第一个候选给最低分
        return list(reversed([0.9 - 0.3 * i for i in range(len(texts))]))

    monkeypatch.setattr(rk_mod, "rerank_pairs", fake_rerank)

    hits = hybrid_retriever.retrieve("Redis 持久化", k=3, deadline_ms=3000)
    assert hits
    scores = [h.score for h in hits]
    assert scores == sorted(scores, reverse=True)
    assert all(h.rerank_score is not None for h in hits)
    assert all(h.score == h.rerank_score for h in hits)
    assert all(0.0 <= h.score <= 1.0 for h in hits)


def test_hybrid_encode_failure_falls_back_to_fts(hybrid_retriever, monkeypatch):
    import services.kb.embedding as emb_mod

    def boom(texts: list[str], **kwargs):
        raise RuntimeError("embedding down")

    monkeypatch.setattr(emb_mod, "encode_texts", boom)
    hits = hybrid_retriever.retrieve("RDB 快照", k=4, deadline_ms=3000)
    assert hits
    assert all(h.source is None for h in hits)
    assert any("RDB" in h.text for h in hits)


def test_hybrid_rerank_failure_keeps_rrf_order(hybrid_retriever, monkeypatch):
    from core.config import get_config
    import services.kb.rerank as rk_mod

    monkeypatch.setattr(get_config(), "kb_rerank_enabled", True, raising=False)

    def boom(query: str, texts: list[str], **kwargs):
        raise RuntimeError("rerank down")

    monkeypatch.setattr(rk_mod, "rerank_pairs", boom)
    hits = hybrid_retriever.retrieve("Redis 持久化", k=3, deadline_ms=3000)
    assert hits
    assert all(h.rerank_score is None for h in hits)


def test_hybrid_not_applicable_to_asr_mode(hybrid_retriever):
    hits = hybrid_retriever.retrieve(
        "RDB 快照是什么", k=4, deadline_ms=80, mode="asr_realtime"
    )
    # asr 模式不进混合: 无 source 字段
    assert hits
    assert all(h.source is None for h in hits)


def test_hybrid_disabled_behaves_like_legacy(hybrid_retriever, monkeypatch):
    from core.config import get_config

    monkeypatch.setattr(get_config(), "kb_hybrid_enabled", False, raising=False)
    hits = hybrid_retriever.retrieve("RDB 快照", k=4, deadline_ms=3000)
    assert hits
    assert all(h.source is None for h in hits)


def test_hybrid_info_out_param(hybrid_retriever):
    info: dict = {}
    hybrid_retriever.retrieve("Redis 持久化", k=3, deadline_ms=3000, info=info)
    assert info.get("hybrid") is True
    assert info.get("reranked") is False
    assert isinstance(info.get("fts_hits"), int)
    assert isinstance(info.get("vector_hits"), int)


# ---------------------------------------------------------------------------
# indexer: 向量化 + 回填 + 失败降级
# ---------------------------------------------------------------------------


def _kb_fixture(tmp_path, monkeypatch, *, embedding_enabled: bool):
    from core import config as cfg_mod
    from services.kb import indexer

    kb_dir = tmp_path / "kb"
    kb_dir.mkdir()
    (kb_dir / "a.md").write_text("# A\n\nRDB 是快照持久化方式。\n", encoding="utf-8")

    cfg = cfg_mod.get_config()
    monkeypatch.setattr(cfg, "kb_dir", str(kb_dir), raising=False)
    monkeypatch.setattr(cfg, "kb_db_path", str(tmp_path / "kb.sqlite"), raising=False)
    monkeypatch.setattr(cfg, "kb_enabled", True, raising=False)
    monkeypatch.setattr(cfg, "kb_embedding_enabled", embedding_enabled, raising=False)
    indexer.reset()
    return indexer


def test_indexer_backfill_idempotent(tmp_path, monkeypatch):
    from services.kb import indexer
    import services.kb.embedding as emb_mod

    indexer_mod = _kb_fixture(tmp_path, monkeypatch, embedding_enabled=False)
    info = indexer_mod.reindex()
    assert info["reindexed_files"] == 1
    assert info["total_vectors"] == 0

    monkeypatch.setattr(
        emb_mod,
        "encode_texts",
        _fake_encode_builder({}, default=[0, 0, 0, 0, 0, 0, 0, 1]),
    )
    from core.config import get_config

    monkeypatch.setattr(get_config(), "kb_embedding_enabled", True, raising=False)

    info2 = indexer_mod.reindex()
    assert info2["reindexed_files"] == 0  # 文件未变
    assert info2["vector_backfilled_files"] == 1
    assert info2["total_vectors"] == info2["total_chunks"]

    info3 = indexer_mod.reindex()
    assert info3["vector_backfilled_files"] == 0
    assert info3["total_vectors"] == info3["total_chunks"]


def test_indexer_embedding_failure_degrades_to_fts(tmp_path, monkeypatch):
    import services.kb.embedding as emb_mod

    indexer_mod = _kb_fixture(tmp_path, monkeypatch, embedding_enabled=True)

    def boom(texts: list[str], **kwargs):
        raise RuntimeError("model missing")

    monkeypatch.setattr(emb_mod, "encode_texts", boom)
    info = indexer_mod.reindex()
    assert info["reindexed_files"] == 1  # 索引本身成功
    assert info["total_vectors"] == 0
    assert info["total_chunks"] >= 1


def test_deferred_reindex_backfills_in_background(tmp_path, monkeypatch):
    import time

    import services.kb.embedding as emb_mod

    monkeypatch.setattr(
        emb_mod,
        "encode_texts",
        _fake_encode_builder({}, default=[0, 0, 0, 0, 0, 0, 0, 1]),
    )
    indexer_mod = _kb_fixture(tmp_path, monkeypatch, embedding_enabled=True)
    info = indexer_mod.reindex(defer_vectors=True)
    assert info["total_vectors"] == 0  # 同步阶段不向量化

    deadline = time.time() + 5
    while time.time() < deadline:
        if indexer_mod.stats()["total_vectors"] > 0:
            break
        time.sleep(0.05)
    assert indexer_mod.stats()["total_vectors"] == indexer_mod.stats()["total_chunks"]
    assert indexer_mod.vector_backfill_status()["running"] is False


# ---------------------------------------------------------------------------
# routes: 混合默认 deadline
# ---------------------------------------------------------------------------


@pytest.fixture
def hybrid_app(tmp_path, monkeypatch):
    from core.config import get_config
    from api import kb as kb_api
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from services.kb import indexer

    cfg = get_config()
    monkeypatch.setattr(cfg, "kb_dir", str(tmp_path / "kb"), raising=False)
    monkeypatch.setattr(cfg, "kb_db_path", str(tmp_path / "kb.sqlite"), raising=False)
    monkeypatch.setattr(cfg, "kb_enabled", True, raising=False)
    monkeypatch.setattr(cfg, "kb_hybrid_enabled", True, raising=False)
    monkeypatch.setattr(cfg, "kb_embedding_enabled", True, raising=False)
    monkeypatch.setattr(cfg, "kb_hybrid_modes", ["manual_text"], raising=False)
    monkeypatch.setattr(cfg, "kb_hybrid_deadline_ms", 3210, raising=False)
    indexer.reset()

    app = FastAPI()
    app.include_router(kb_api.router, prefix="/api")
    with TestClient(app) as client:
        yield client
    indexer.reset()


def test_search_default_deadline_uses_hybrid_budget(hybrid_app, monkeypatch):
    import api.kb.routes as routes_mod

    seen: dict = {}

    def spy(query, k, deadline_ms, **kw):
        seen["deadline"] = deadline_ms
        return []

    monkeypatch.setattr(routes_mod.retriever, "retrieve", spy)

    r = hybrid_app.post("/api/kb/search", json={"query": "测试"})
    assert r.status_code == 200
    assert seen["deadline"] == 3210

    r2 = hybrid_app.post("/api/kb/search", json={"query": "测试", "deadline_ms": 100})
    assert r2.status_code == 200
    assert seen["deadline"] == 100


def test_backfill_completes_partially_vectorized_docs(tmp_path, monkeypatch):
    import time

    from core import config as cfg_mod
    from services.kb import indexer
    import services.kb.embedding as emb_mod

    kb_dir = tmp_path / "kb"
    kb_dir.mkdir()
    long = "内容" * 500  # 1000 字, 超过单 chunk 上限的一半, 强制 3 个 chunk
    (kb_dir / "multi.md").write_text(
        "# 文档\n\n" + "\n\n".join(long for _ in range(3)), encoding="utf-8"
    )

    cfg = cfg_mod.get_config()
    monkeypatch.setattr(cfg, "kb_dir", str(kb_dir), raising=False)
    monkeypatch.setattr(cfg, "kb_db_path", str(tmp_path / "kb.sqlite"), raising=False)
    monkeypatch.setattr(cfg, "kb_enabled", True, raising=False)
    monkeypatch.setattr(cfg, "kb_embedding_enabled", False, raising=False)
    indexer.reset()

    info = indexer.reindex()
    assert info["total_chunks"] >= 3
    store = indexer._get_store()
    doc = store.list_docs()[0]
    rows = store.get_doc_chunks(doc["id"])
    assert len(rows) >= 3

    # 模拟中途中断: 只补了前 2 个 chunk
    store.set_chunk_vectors(doc["id"], [r["id"] for r in rows[:2]], [_vec(0), _vec(1)], DIM)
    assert store.count_doc_vectors(doc["id"]) == 2

    monkeypatch.setattr(
        emb_mod,
        "encode_texts",
        _fake_encode_builder({}, default=[0, 0, 0, 0, 0, 0, 0, 1]),
    )
    monkeypatch.setattr(cfg, "kb_embedding_enabled", True, raising=False)
    # 防竞态: 等前一个测试遗留的后台回填线程退出
    deadline = time.time() + 5
    while time.time() < deadline and indexer.vector_backfill_status()["running"]:
        time.sleep(0.05)
    indexer.start_vector_backfill()

    deadline = time.time() + 5
    while time.time() < deadline and store.count_doc_vectors(doc["id"]) < len(rows):
        time.sleep(0.05)
    assert store.count_doc_vectors(doc["id"]) == len(rows)
    assert indexer.vector_backfill_status()["running"] is False

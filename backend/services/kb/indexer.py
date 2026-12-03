"""索引调度器：扫 kb_dir → dispatch loader → chunker → store。"""
from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Any, Optional

from core.config import get_config
from core.logger import get_logger
from services.storage.paths import backend_root

from . import loaders as _loaders  # noqa: F401  触发 register 副作用
from .chunker import chunk_doc
from .store import KBStore

_log = get_logger(__name__)

_store: Optional[KBStore] = None
_lock = threading.RLock()

_FAILED_DOC_EXTENSIONS = {".doc"}
_DOC_FAIL_MSG = "不支持 .doc，请在 Word 里另存为 .docx 后再上传"

# 后台向量回填进度 (上传后异步执行, 避免大文档向量化阻塞 HTTP 请求)
_backfill_state: dict[str, Any] = {
    "running": False,
    "done": 0,
    "total": 0,
    "current": "",
}
_backfill_lock = threading.Lock()


def vector_backfill_status() -> dict[str, Any]:
    with _backfill_lock:
        return dict(_backfill_state)


def start_vector_backfill() -> None:
    """后台线程为缺向量的 doc 补齐向量; 已运行时跳过 (单实例)。"""
    cfg = get_config()
    if not getattr(cfg, "kb_embedding_enabled", False):
        return
    with _backfill_lock:
        if _backfill_state["running"]:
            return
        _backfill_state.update(running=True, done=0, total=0, current="")
    threading.Thread(target=_run_vector_backfill, name="kb-vec-backfill", daemon=True).start()


def _run_vector_backfill() -> None:
    try:
        from .embedding import encode_texts  # noqa: F401 触发惰性模型加载

        store = _get_store()
        while True:
            # 含"只补了一半"的文档: 中途中断(重启/异常)后能接着补完
            pending = []
            for d in store.list_docs():
                chunk_count = int(d.get("chunk_count") or 0)
                if d.get("status") != "ok" or chunk_count <= 0:
                    continue
                missing = chunk_count - store.count_doc_vectors(d["id"])
                if missing > 0:
                    pending.append((d, missing))
            if not pending:
                break
            with _backfill_lock:
                _backfill_state["total"] = sum(m for _, m in pending)
                _backfill_state["done"] = 0
            for doc, _missing in pending:
                try:
                    with _backfill_lock:
                        _backfill_state["current"] = doc["path"]
                    rows = store.get_doc_chunks(doc["id"])
                    for i in range(0, len(rows), 16):
                        batch = rows[i : i + 16]
                        arr = encode_texts([r["text"] for r in batch])
                        store.set_chunk_vectors(
                            doc["id"],
                            [r["id"] for r in batch],
                            [v.tobytes() for v in arr],
                            int(arr.shape[1]),
                        )
                        with _backfill_lock:
                            _backfill_state["done"] += len(batch)
                    _log.info("kb 向量回填完成 %s (%d chunks)", doc["path"], len(rows))
                except Exception as e:
                    _log.warning("kb 向量回填失败 %s: %s", doc["path"], e)
    except Exception as e:  # pragma: no cover
        _log.warning("kb 向量后台回填异常退出: %s", e)
    finally:
        with _backfill_lock:
            _backfill_state.update(running=False, current="")


def resolve_path(path_str: str) -> Path:
    """相对路径按 backend_root 解析; 绝对路径原样返回。"""
    p = Path(path_str)
    if p.is_absolute():
        return p
    return Path(backend_root()) / p


def _resolved_db_path() -> str:
    return str(resolve_path(get_config().kb_db_path))


def _get_store() -> KBStore:
    global _store
    with _lock:
        db_path = _resolved_db_path()
        if _store is None or _store.db_path != db_path:
            _store = KBStore(db_path)
            _store.init_schema()
        return _store


def reset() -> None:
    """测试辅助：丢弃单例，下次 _get_store() 会按当前 config 重建。"""
    global _store
    with _lock:
        _store = None


def list_docs(
    limit: Optional[int] = None,
    *,
    path_prefix: Optional[str] = None,
) -> list[dict[str, Any]]:
    return _get_store().list_docs(limit=limit, path_prefix=path_prefix)


def get_doc_text(
    rel_path: str,
    *,
    path_prefix: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """读取单篇已索引文档全文；path_prefix 用于限制可访问目录。"""
    normalized = (rel_path or "").strip().replace("\\", "/").strip("/")
    if not normalized:
        return None
    return _get_store().get_doc_text(normalized, path_prefix=path_prefix)


def stats() -> dict[str, Any]:
    return _get_store().stats()


def reindex(defer_vectors: bool = False) -> dict[str, Any]:
    """全量重建索引。

    ``defer_vectors=True`` 时跳过同步向量化 (上传/HTTP 路径用), 结束后在后台
    线程补齐向量, 大文档上传不会阻塞请求。
    """
    cfg = get_config()
    kb_dir = resolve_path(cfg.kb_dir)
    kb_dir.mkdir(parents=True, exist_ok=True)
    store = _get_store()
    allowed = {ext.lower() for ext in cfg.kb_file_extensions}
    reindexed = 0
    backfilled = 0
    on_disk: set[str] = set()

    for path in sorted(kb_dir.rglob("*")):
        if not path.is_file():
            continue
        try:
            rel = str(path.relative_to(kb_dir)).replace(os.sep, "/")
        except ValueError:
            continue
        ext = path.suffix.lower()
        on_disk.add(rel)

        if ext in _FAILED_DOC_EXTENSIONS:
            try:
                st = path.stat()
                store.upsert_doc(rel, st.st_mtime, st.st_size, "unsupported", None)
                store.set_status(rel, "failed", _DOC_FAIL_MSG)
            except Exception as e:  # pragma: no cover
                _log.warning("kb indexer 记录 .doc 失败 %s: %s", rel, e)
            continue

        if ext not in allowed:
            continue

        loader = _loaders.dispatch_loader(path)
        if loader is None:
            continue

        try:
            stat = path.stat()
        except OSError as e:
            _log.warning("kb indexer stat 失败 %s: %s", rel, e)
            continue

        existing = store.get_doc(rel)
        if (
            existing
            and existing["mtime"] == stat.st_mtime
            and existing["size"] == stat.st_size
            and existing["status"] == "ok"
        ):
            if not defer_vectors and getattr(cfg, "kb_embedding_enabled", False):
                try:
                    from .embedding import encode_texts

                    rows = store.get_doc_chunks(existing["id"])
                    # 含"只补了一半"的文档 (中途中断后接着补完)
                    if rows and store.count_doc_vectors(existing["id"]) < len(rows):
                        arr = encode_texts([r["text"] for r in rows])
                        store.set_chunk_vectors(
                            existing["id"],
                            [r["id"] for r in rows],
                            [v.tobytes() for v in arr],
                            int(arr.shape[1]),
                        )
                        backfilled += 1
                except Exception as e:
                    _log.warning("kb indexer 向量回填失败 %s: %s", rel, e)
            continue

        try:
            raw = loader.load(path, rel_path=rel)
            doc_id = store.upsert_doc(
                path=rel,
                mtime=stat.st_mtime,
                size=stat.st_size,
                loader=getattr(loader, "name", "unknown"),
                title=raw.title,
            )
            chunks = chunk_doc(raw, max_chars=cfg.kb_chunk_max_chars)
            vectors: Optional[list[bytes]] = None
            vec_dim = 0
            if not defer_vectors and getattr(cfg, "kb_embedding_enabled", False) and chunks:
                try:
                    from .embedding import encode_texts

                    arr = encode_texts([c.text for c in chunks])
                    vectors = [v.tobytes() for v in arr]
                    vec_dim = int(arr.shape[1])
                except Exception as e:
                    _log.warning("kb indexer 向量化失败 %s (降级纯 FTS): %s", rel, e)
            store.replace_chunks(doc_id, chunks, vectors=vectors, vec_dim=vec_dim)
            reindexed += 1
        except Exception as e:
            _log.warning("kb indexer 加载 %s 失败：%s", rel, e)
            try:
                store.upsert_doc(
                    rel,
                    stat.st_mtime,
                    stat.st_size,
                    getattr(loader, "name", "unknown"),
                    None,
                )
                store.set_status(rel, "failed", str(e)[:500])
            except Exception as inner:  # pragma: no cover
                _log.warning("kb indexer 记录失败状态时再次失败 %s: %s", rel, inner)

    for row in store.list_docs():
        if row["path"] not in on_disk:
            store.delete_doc(row["path"])

    info = store.stats()
    info["reindexed_files"] = reindexed
    info["vector_backfilled_files"] = backfilled
    if defer_vectors:
        start_vector_backfill()
    return info


def reindex_file(rel_path: str, defer_vectors: bool = False) -> dict[str, Any]:
    """按相对路径重建单文件索引；文件不存在时删除记录。"""
    cfg = get_config()
    path = resolve_path(cfg.kb_dir) / rel_path
    store = _get_store()
    if not path.exists():
        store.delete_doc(rel_path)
        return store.stats()
    return reindex(defer_vectors=defer_vectors)


def remove_file(rel_path: str) -> None:
    """删除索引 + 磁盘文件。失败不抛。"""
    store = _get_store()
    store.delete_doc(rel_path)
    full = resolve_path(get_config().kb_dir) / rel_path
    try:
        if full.exists():
            full.unlink()
    except Exception as e:  # pragma: no cover
        _log.warning("kb indexer remove_file 删除磁盘文件失败 %s: %s", rel_path, e)


__all__ = [
    "reset",
    "list_docs",
    "get_doc_text",
    "stats",
    "reindex",
    "reindex_file",
    "remove_file",
    "resolve_path",
]

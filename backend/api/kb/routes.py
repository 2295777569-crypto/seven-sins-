"""Knowledge base HTTP API:

- GET  /api/kb/status         总开关 + 文档/分块计数 + 依赖可用性
- GET  /api/kb/docs           已索引文档列表
- POST /api/kb/search         手动检索 (知识库面板用)
- GET  /api/kb/hits/recent    最近一段时间的命中历史
- POST /api/kb/upload         上传单个文件 (.md/.txt/.docx/.pdf 等),自动 reindex
- GET  /api/kb/doc?path=      读取单篇已索引文档全文
- GET  /api/kb/doc/raw?path=  读取原始文本文件 (.md/.markdown/.txt/.log)
- POST /api/kb/intro-search   介绍稿目录轻量检索（实时提示用）
- GET  /api/kb/intro-docs     介绍稿文档列表（限定 intro-script/）
- POST /api/kb/intro-upload   上传介绍稿（强制写入 intro-script/）
- GET  /api/kb/intro-doc      读取介绍稿全文
- DELETE /api/kb/intro-docs   删除介绍稿
- POST /api/kb/reindex        强制全量重建索引
- DELETE /api/kb/docs?path=   删除指定文档及其索引

所有写操作都会被 LAN 鉴权保护 (main.py middleware), 这里只做参数校验。
"""
from __future__ import annotations

import importlib
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from core.config import get_config
from core.resource_lanes import ResourceLaneBusyError, run_low_priority
from services.kb import indexer, retriever
from services.kb.recent_hits import global_recent_hits

router = APIRouter()


def _dep_ok(mod: str) -> bool:
    try:
        importlib.import_module(mod)
        return True
    except Exception:
        return False


async def _run_kb_low_priority(fn, *args, **kwargs):
    try:
        return await run_low_priority(fn, *args, **kwargs)
    except ResourceLaneBusyError as e:
        raise HTTPException(status_code=429, detail="后台低优先级队列繁忙，请稍后重试") from e


INTRO_SCRIPT_PREFIX = "intro-script"


def _normalize_prefix(prefix: Optional[str]) -> str:
    value = (prefix or "").strip().replace("\\", "/").strip("/")
    if not value:
        return ""
    if Path(value).is_absolute() or any(part in ("..", "") for part in Path(value).parts):
        raise HTTPException(status_code=400, detail="invalid path prefix")
    return value


def _normalize_rel_path(path: str) -> str:
    value = (path or "").strip().replace("\\", "/").strip("/")
    if not value or Path(value).is_absolute() or any(part in ("..", "") for part in Path(value).parts):
        raise HTTPException(status_code=400, detail="invalid path")
    return value


def _ensure_path_prefix(path: str, prefix: Optional[str]) -> str:
    normalized = _normalize_rel_path(path)
    expected = _normalize_prefix(prefix)
    if expected and normalized != expected and not normalized.startswith(expected + "/"):
        raise HTTPException(status_code=400, detail="path outside requested prefix")
    return normalized


class SearchReq(BaseModel):
    query: str
    k: int = Field(default=4, ge=1, le=20)
    min_score: float = Field(default=0.0, ge=0.0)
    deadline_ms: Optional[int] = Field(default=None, ge=10, le=5000)
    path_prefix: Optional[str] = None


class IntroSearchReq(BaseModel):
    query: str
    k: int = Field(default=3, ge=1, le=5)
    min_score: float = Field(default=0.0, ge=0.0)
    deadline_ms: int = Field(default=120, ge=10, le=1000)


@router.get("/kb/status")
async def kb_status() -> dict:
    cfg = get_config()
    s = await _run_kb_low_priority(indexer.stats)
    embedding_loaded = False
    reranker_loaded = False
    if getattr(cfg, "kb_embedding_enabled", False):
        try:
            from services.kb import embedding as emb_mod

            embedding_loaded = emb_mod.get_embedding_service().is_loaded
        except Exception:
            embedding_loaded = False
    if getattr(cfg, "kb_rerank_enabled", False):
        try:
            from services.kb import rerank as rk_mod

            reranker_loaded = rk_mod.get_rerank_service().is_loaded
        except Exception:
            reranker_loaded = False
    deps = {
        "docx": _dep_ok("docx"),
        "pdf": _dep_ok("pypdf"),
        "ocr": _dep_ok("rapidocr_onnxruntime") and bool(getattr(cfg, "kb_ocr_enabled", False)),
        "vision": _dep_ok("fitz") and bool(getattr(cfg, "kb_vision_caption_enabled", False)),
        "embedding": embedding_loaded,
        "reranker": reranker_loaded,
    }
    return {
        "enabled": bool(getattr(cfg, "kb_enabled", False)),
        "trigger_modes": list(getattr(cfg, "kb_trigger_modes", []) or []),
        "top_k": int(getattr(cfg, "kb_top_k", 4) or 4),
        "deadline_ms": int(getattr(cfg, "kb_deadline_ms", 150) or 150),
        "asr_deadline_ms": int(getattr(cfg, "kb_asr_deadline_ms", 80) or 80),
        "deps": deps,
        "hybrid_enabled": bool(getattr(cfg, "kb_hybrid_enabled", False)),
        "embedding_enabled": bool(getattr(cfg, "kb_embedding_enabled", False)),
        "hybrid_modes": list(getattr(cfg, "kb_hybrid_modes", []) or []),
        "hybrid_deadline_ms": int(getattr(cfg, "kb_hybrid_deadline_ms", 3000) or 3000),
        "embedding_model": getattr(cfg, "kb_embedding_model", ""),
        "rerank_model": getattr(cfg, "kb_rerank_model", ""),
        "rerank_enabled": bool(getattr(cfg, "kb_rerank_enabled", True)),
        "vector_backfill": indexer.vector_backfill_status(),
        **s,
    }


@router.get("/kb/docs")
async def kb_docs(limit: Optional[int] = None, path_prefix: Optional[str] = None) -> dict:
    prefix = _normalize_prefix(path_prefix)
    items = await _run_kb_low_priority(indexer.list_docs, limit, path_prefix=prefix)
    return {"items": items}


@router.post("/kb/search")
async def kb_search(req: SearchReq) -> dict:
    cfg = get_config()
    default_deadline = (
        int(getattr(cfg, "kb_hybrid_deadline_ms", 3000) or 3000)
        if retriever.hybrid_applicable("manual_text")
        else int(getattr(cfg, "kb_deadline_ms", 150) or 150)
    )
    deadline = req.deadline_ms or default_deadline
    prefix = _normalize_prefix(req.path_prefix)
    info: dict = {}
    hits = await _run_kb_low_priority(
        lambda: retriever.retrieve(
            req.query,
            req.k,
            deadline,
            mode="manual_text",
            force=True,
            path_prefix=prefix,
            info=info,
        )
    )
    if req.min_score > 0:
        hits = [h for h in hits if h.score >= req.min_score]
    excerpt_chars = int(getattr(cfg, "kb_prompt_excerpt_chars", 300) or 300)
    return {
        "hits": [
            {
                "path": h.path,
                "section_path": h.section_path,
                "page": h.page,
                "origin": h.origin,
                "score": h.score,
                "excerpt": h.excerpt(excerpt_chars),
                "source": h.source,
                "rerank_score": h.rerank_score,
            }
            for h in hits
        ],
        "search_info": info,
    }


@router.get("/kb/doc")
async def kb_doc(path: str, path_prefix: Optional[str] = None) -> dict:
    normalized = _ensure_path_prefix(path, path_prefix)
    doc = await _run_kb_low_priority(
        indexer.get_doc_text,
        normalized,
        path_prefix=_normalize_prefix(path_prefix),
    )
    if doc is None:
        raise HTTPException(status_code=404, detail="document not found")
    return doc


_RAW_TEXT_EXTENSIONS = {".md", ".markdown", ".txt", ".log"}


@router.get("/kb/doc/raw")
async def kb_doc_raw(path: str) -> dict:
    """读取原始文本文件 (.md/.markdown/.txt/.log),供前端查看器渲染;不做索引查询。"""
    normalized = _normalize_rel_path(path)
    if Path(normalized).suffix.lower() not in _RAW_TEXT_EXTENSIONS:
        raise HTTPException(status_code=415, detail="raw view only supports .md/.markdown/.txt/.log")
    kb_dir = Path(indexer.resolve_path(getattr(get_config(), "kb_dir", "data/kb"))).resolve()
    full = (kb_dir / normalized).resolve()
    if not full.is_relative_to(kb_dir):
        raise HTTPException(status_code=400, detail="invalid path")
    if not full.is_file():
        raise HTTPException(status_code=404, detail="file not found")
    try:
        text = full.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"failed to read file: {e}") from e
    return {"path": normalized, "text": text}


@router.get("/kb/hits/recent")
async def kb_hits_recent(limit: int = 50) -> dict:
    return {"items": global_recent_hits().list(limit=limit)}


def _safe_rel_path(subdir: str, filename: str, allowed_exts: set[str]) -> Path:
    """阻断 path traversal、绝对路径、不允许的扩展名 (.doc 单独 415)。"""
    name = (filename or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="filename required")
    if "/" in name or "\\" in name:
        raise HTTPException(status_code=400, detail="filename must not contain path separators")

    sub = (subdir or "").strip().strip("/").strip("\\")
    if sub:
        if any(p in ("..", "") for p in Path(sub).parts) or Path(sub).is_absolute():
            raise HTTPException(status_code=400, detail="path traversal detected")
        rel = Path(sub) / name
    else:
        rel = Path(name)

    if any(p in ("..", "") for p in rel.parts) or rel.is_absolute():
        raise HTTPException(status_code=400, detail="path traversal detected")

    ext = rel.suffix.lower()
    if ext == ".doc":
        raise HTTPException(
            status_code=415,
            detail="不支持 .doc, 请在 Word 中另存为 .docx 后再上传。",
        )
    if ext not in allowed_exts:
        raise HTTPException(status_code=415, detail=f"扩展名 {ext} 不在白名单内")
    return rel


async def _save_upload(file: UploadFile, subdir: str) -> dict:
    cfg = get_config()
    allowed = {e.lower() for e in (getattr(cfg, "kb_file_extensions", []) or [])}
    rel = _safe_rel_path(subdir, file.filename or "", allowed)

    max_bytes = int(getattr(cfg, "kb_max_upload_bytes", 20 * 1024 * 1024) or 0)
    content = await file.read(max_bytes + 1)
    if len(content) > max_bytes:
        raise HTTPException(status_code=413, detail=f"文件超过限额 {max_bytes} bytes")

    kb_dir = Path(indexer.resolve_path(getattr(cfg, "kb_dir", "data/kb")))
    dest = kb_dir / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(content)

    rel_str = str(rel).replace("\\", "/")
    # 向量化在后台线程补齐, 上传请求立即返回 (大文档在 CPU 上向量化可能耗时数十分钟)
    info = await _run_kb_low_priority(indexer.reindex_file, rel_str, defer_vectors=True)
    return {
        "path": rel_str,
        "size": len(content),
        "indexed": info,
    }


@router.post("/kb/upload")
async def kb_upload(
    file: UploadFile = File(...),
    subdir: str = Form(default=""),
) -> dict:
    return await _save_upload(file, subdir)


@router.get("/kb/intro-docs")
async def kb_intro_docs(limit: int = 100) -> dict:
    items = await _run_kb_low_priority(
        indexer.list_docs,
        limit,
        path_prefix=INTRO_SCRIPT_PREFIX,
    )
    return {"items": items}


@router.post("/kb/intro-upload")
async def kb_intro_upload(file: UploadFile = File(...)) -> dict:
    return await _save_upload(file, INTRO_SCRIPT_PREFIX)


@router.get("/kb/intro-doc")
async def kb_intro_doc(path: str) -> dict:
    normalized = _ensure_path_prefix(path, INTRO_SCRIPT_PREFIX)
    doc = await _run_kb_low_priority(
        indexer.get_doc_text,
        normalized,
        path_prefix=INTRO_SCRIPT_PREFIX,
    )
    if doc is None:
        raise HTTPException(status_code=404, detail="introduction document not found")
    return doc


@router.post("/kb/intro-search")
async def kb_intro_search(req: IntroSearchReq) -> dict:
    """面试实时提示：限定介绍稿目录，独立线程池，短 deadline，不记录问题原文。"""
    hits = await run_in_threadpool(
        retriever.retrieve,
        req.query,
        req.k,
        req.deadline_ms,
        mode="intro_script",
        force=True,
        path_prefix=INTRO_SCRIPT_PREFIX,
        log_query=False,
        record_recent=False,
    )
    if req.min_score > 0:
        hits = [h for h in hits if h.score >= req.min_score]
    return {
        "hits": [
            {
                "path": h.path,
                "section_path": h.section_path,
                "page": h.page,
                "score": h.score,
                "excerpt": h.excerpt(240),
            }
            for h in hits
        ]
    }


@router.delete("/kb/intro-docs")
async def kb_intro_delete(path: str) -> dict:
    normalized = _ensure_path_prefix(path, INTRO_SCRIPT_PREFIX)
    await _run_kb_low_priority(indexer.remove_file, normalized)
    return {"ok": True, "path": normalized}


class ReindexReq(BaseModel):
    force: bool = False


@router.post("/kb/reindex")
async def kb_reindex(req: Optional[ReindexReq] = None) -> dict:
    # 向量化转入后台线程, 避免「重建索引」按钮长时间挂起
    info = await _run_kb_low_priority(indexer.reindex, defer_vectors=True)
    return info


@router.delete("/kb/docs")
async def kb_delete_doc(path: str) -> dict:
    p = (path or "").strip()
    if not p:
        raise HTTPException(status_code=400, detail="path required")
    if Path(p).is_absolute() or any(part in ("..",) for part in Path(p).parts):
        raise HTTPException(status_code=400, detail="invalid path")
    await _run_kb_low_priority(indexer.remove_file, p)
    return {"ok": True, "path": p}

"""本地重排模型服务 (bge-reranker 系列): 与 embedding.py 相同的惰性加载骨架。

retriever 只调用模块级入口 rerank_pairs(); 测试直接 monkeypatch 它。
"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Optional

from core.config import get_config
from core.logger import get_logger

_log = get_logger(__name__)

_FAIL_COOLDOWN_SEC = 60.0
_RERANK_LOCK = threading.Lock()

_services: dict[str, "RerankService"] = {}
_services_lock = threading.Lock()


class RerankService:
    def __init__(self, model_name: str):
        self.model_name = model_name
        self._model = None
        self._tokenizer = None
        self._lock = threading.Lock()
        self._loading = False
        self._load_failed_until = 0.0
        self._last_load_error = ""

    @property
    def is_loaded(self) -> bool:
        return self._model is not None

    @property
    def is_loading(self) -> bool:
        return self._loading

    @property
    def load_error(self) -> str:
        return self._last_load_error

    def load_model(self) -> None:
        with self._lock:
            if self._model is not None:
                return
            if time.monotonic() < self._load_failed_until:
                raise RuntimeError(self._last_load_error or "rerank model load failed")
            self._loading = True
            try:
                import torch
                from transformers import AutoModelForSequenceClassification, AutoTokenizer

                threads = int(getattr(get_config(), "kb_embedding_threads", 0) or 0)
                torch.set_num_threads(threads if threads > 0 else min(12, os.cpu_count() or 4))
                cache = Path.home() / ".cache" / "huggingface" / "hub"
                self._tokenizer = AutoTokenizer.from_pretrained(
                    self.model_name, cache_dir=str(cache), local_files_only=True
                )
                self._model = AutoModelForSequenceClassification.from_pretrained(
                    self.model_name, cache_dir=str(cache), local_files_only=True
                )
                self._model.eval()
                self._load_failed_until = 0.0
                self._last_load_error = ""
                _log.info("kb rerank model loaded: %s", self.model_name)
            except Exception as e:
                self._load_failed_until = time.monotonic() + _FAIL_COOLDOWN_SEC
                self._last_load_error = str(e)[:200]
                raise
            finally:
                self._loading = False

    def score(self, query: str, texts: list[str], batch_size: int = 16) -> list[float]:
        with _RERANK_LOCK:
            if self._model is None:
                self.load_model()
            import torch

            scores: list[float] = []
            for i in range(0, len(texts), batch_size):
                batch = texts[i : i + batch_size]
                enc = self._tokenizer(
                    [query] * len(batch),
                    batch,
                    padding=True,
                    truncation=True,
                    max_length=512,
                    return_tensors="pt",
                )
                with torch.no_grad():
                    logits = self._model(**enc).logits
                    probs = torch.sigmoid(logits).view(-1)
                scores.extend(probs.cpu().numpy().tolist())
            return scores


def get_rerank_service(model_name: Optional[str] = None) -> RerankService:
    name = model_name or str(getattr(get_config(), "kb_rerank_model", "") or "")
    with _services_lock:
        svc = _services.get(name)
        if svc is None:
            svc = RerankService(name)
            _services.clear()
            _services[name] = svc
        return svc


def rerank_pairs(query: str, texts: list[str], *, model_name: Optional[str] = None) -> list[float]:
    """唯一入口: retriever 只调它; 测试直接 monkeypatch 本函数。"""
    return get_rerank_service(model_name).score(query, texts)


def evict(model_name: Optional[str] = None) -> None:
    with _services_lock:
        if model_name is None:
            _services.clear()
        else:
            _services.pop(model_name, None)


__all__ = ["rerank_pairs", "get_rerank_service", "RerankService", "evict"]

"""本地嵌入模型服务 (BAAI/bge 系列): 惰性加载 + 串行推理。

镜像 services/stt/engines.py 的 FunASRSTT 模式: 构造器廉价、load_model 内
lazy import torch/transformers、60s 失败冷却、模块级推理锁。

indexer/retriever 只调用模块级入口 encode_texts(); 测试直接 monkeypatch 它,
永不触发 torch 加载。
"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Optional

import numpy as np

from core.config import get_config
from core.logger import get_logger

_log = get_logger(__name__)

_FAIL_COOLDOWN_SEC = 60.0
_INFER_LOCK = threading.Lock()

_services: dict[str, "EmbeddingService"] = {}
_services_lock = threading.Lock()


class EmbeddingService:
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
                raise RuntimeError(self._last_load_error or "embedding model load failed")
            self._loading = True
            try:
                import torch
                from transformers import AutoModel, AutoTokenizer

                threads = int(getattr(get_config(), "kb_embedding_threads", 0) or 0)
                torch.set_num_threads(threads if threads > 0 else min(12, os.cpu_count() or 4))
                cache = Path.home() / ".cache" / "huggingface" / "hub"
                self._tokenizer = AutoTokenizer.from_pretrained(
                    self.model_name, cache_dir=str(cache), local_files_only=True
                )
                self._model = AutoModel.from_pretrained(
                    self.model_name, cache_dir=str(cache), local_files_only=True
                )
                self._model.eval()
                self._load_failed_until = 0.0
                self._last_load_error = ""
                _log.info("kb embedding model loaded: %s", self.model_name)
            except Exception as e:
                self._load_failed_until = time.monotonic() + _FAIL_COOLDOWN_SEC
                self._last_load_error = str(e)[:200]
                raise
            finally:
                self._loading = False

    def encode(self, texts: list[str], batch_size: int = 16) -> np.ndarray:
        with _INFER_LOCK:
            if self._model is None:
                self.load_model()
            import torch

            max_len = int(getattr(get_config(), "kb_embedding_max_tokens", 512) or 512)
            out: list[np.ndarray] = []
            for i in range(0, len(texts), batch_size):
                batch = texts[i : i + batch_size]
                enc = self._tokenizer(
                    batch,
                    padding=True,
                    truncation=True,
                    max_length=max_len,
                    return_tensors="pt",
                )
                with torch.no_grad():
                    hidden = self._model(**enc).last_hidden_state
                    vec = torch.nn.functional.normalize(hidden[:, 0, :], p=2, dim=1)
                out.append(vec.cpu().numpy())
            if not out:
                return np.zeros((0, 1024), dtype=np.float32)
            return np.vstack(out)


def get_embedding_service(model_name: Optional[str] = None) -> EmbeddingService:
    name = model_name or str(getattr(get_config(), "kb_embedding_model", "") or "")
    with _services_lock:
        svc = _services.get(name)
        if svc is None:
            svc = EmbeddingService(name)
            _services.clear()
            _services[name] = svc
        return svc


def encode_texts(texts: list[str], *, model_name: Optional[str] = None) -> np.ndarray:
    """唯一入口: indexer/retriever 只调它; 测试直接 monkeypatch 本函数。"""
    return get_embedding_service(model_name).encode(texts)


def evict(model_name: Optional[str] = None) -> None:
    with _services_lock:
        if model_name is None:
            _services.clear()
        else:
            _services.pop(model_name, None)


__all__ = ["encode_texts", "get_embedding_service", "EmbeddingService", "evict"]

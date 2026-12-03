"""SQLite + FTS5 持久层。

关键设计:
- `kb_fts` 是独立 FTS5 表, rowid 与 `kb_chunk.id` 对齐; 不使用 content= 映射。
- 写入 FTS 时把 `kb_chunk.text` 做 CJK bigram 化, 让 unicode61 tokenizer 能检索中文短语。
- `kb_chunk` 存原文; SELECT 时从 JOIN 里取原文, 不从 FTS 里读。
- 短连接 + WAL + check_same_thread=False, 让 retriever watchdog 主线程能 interrupt 子线程查询。
"""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Any, Iterable, Optional

from core.logger import get_logger

from ._tokenize import cjk_bigram_text
from .types import Chunk

_log = get_logger(__name__)


def _normalize_prefix(path_prefix: Optional[str]) -> str:
    return (path_prefix or "").strip().replace("\\", "/").strip("/")


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _prefix_pattern(path_prefix: Optional[str]) -> Optional[str]:
    prefix = _normalize_prefix(path_prefix)
    if not prefix:
        return None
    return _escape_like(prefix) + "/%"


def _path_in_prefix(path: str, path_prefix: Optional[str]) -> bool:
    prefix = _normalize_prefix(path_prefix)
    if not prefix:
        return True
    normalized = (path or "").replace("\\", "/").strip("/")
    return normalized == prefix or normalized.startswith(prefix + "/")


_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS kb_doc (
  id      INTEGER PRIMARY KEY,
  path    TEXT NOT NULL UNIQUE,
  mtime   REAL NOT NULL,
  size    INTEGER NOT NULL DEFAULT 0,
  loader  TEXT NOT NULL,
  title   TEXT,
  status  TEXT NOT NULL DEFAULT 'ok',
  error   TEXT
);

CREATE TABLE IF NOT EXISTS kb_chunk (
  id           INTEGER PRIMARY KEY,
  doc_id       INTEGER NOT NULL REFERENCES kb_doc(id) ON DELETE CASCADE,
  section_path TEXT,
  page         INTEGER,
  ord          INTEGER NOT NULL,
  text         TEXT NOT NULL,
  origin       TEXT NOT NULL DEFAULT 'text'
);

CREATE TABLE IF NOT EXISTS kb_attachment (
  id       INTEGER PRIMARY KEY,
  chunk_id INTEGER NOT NULL REFERENCES kb_chunk(id) ON DELETE CASCADE,
  kind     TEXT NOT NULL,
  mime     TEXT NOT NULL,
  path     TEXT
);

CREATE VIRTUAL TABLE IF NOT EXISTS kb_fts USING fts5(
  chunk_text,
  tokenize='unicode61 remove_diacritics 2'
);

CREATE TABLE IF NOT EXISTS kb_chunk_vec (
  chunk_id INTEGER PRIMARY KEY REFERENCES kb_chunk(id) ON DELETE CASCADE,
  dim      INTEGER NOT NULL,
  vec      BLOB NOT NULL
);
"""


class KBStore:
    def __init__(self, db_path: str):
        self.db_path = db_path
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=5.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def close(self) -> None:
        pass

    def init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(_SCHEMA_SQL)

    def list_tables(self) -> set[str]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table','view')"
            ).fetchall()
        return {r["name"] for r in rows}

    def upsert_doc(
        self,
        path: str,
        mtime: float,
        size: int,
        loader: str,
        title: Optional[str],
    ) -> int:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO kb_doc(path, mtime, size, loader, title, status, error)
                VALUES(?,?,?,?,?,'ok',NULL)
                ON CONFLICT(path) DO UPDATE SET
                    mtime=excluded.mtime,
                    size=excluded.size,
                    loader=excluded.loader,
                    title=excluded.title,
                    status='ok',
                    error=NULL
                """,
                (path, mtime, size, loader, title),
            )
            row = conn.execute("SELECT id FROM kb_doc WHERE path=?", (path,)).fetchone()
            return int(row["id"])

    def set_status(self, path: str, status: str, error: Optional[str]) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE kb_doc SET status=?, error=? WHERE path=?",
                (status, error, path),
            )

    def delete_doc(self, path: str) -> None:
        """删 kb_doc + 先清相关 FTS 行 (外键 cascade 不会触及 FTS 独立表)。"""
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT id FROM kb_doc WHERE path=?", (path,)).fetchone()
            if row is None:
                return
            conn.execute(
                "DELETE FROM kb_fts WHERE rowid IN (SELECT id FROM kb_chunk WHERE doc_id=?)",
                (row["id"],),
            )
            conn.execute("DELETE FROM kb_doc WHERE id=?", (row["id"],))

    def get_doc(self, path: str) -> Optional[dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM kb_doc WHERE path=?", (path,)).fetchone()
        return dict(row) if row else None

    def list_docs(
        self,
        limit: Optional[int] = None,
        *,
        path_prefix: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        sql = (
            "SELECT d.*, "
            "(SELECT COUNT(*) FROM kb_chunk c WHERE c.doc_id=d.id) AS chunk_count "
            "FROM kb_doc d"
        )
        params: list[Any] = []
        pattern = _prefix_pattern(path_prefix)
        if pattern:
            sql += " WHERE d.path LIKE ? ESCAPE '\\'"
            params.append(pattern)
        sql += " ORDER BY d.path"
        if limit is not None:
            sql += f" LIMIT {int(limit)}"
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def get_doc_text(
        self,
        path: str,
        *,
        path_prefix: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        """按文档路径读取已索引全文；可选前缀用于隔离介绍稿目录。"""
        if not _path_in_prefix(path, path_prefix):
            return None
        with self._connect() as conn:
            doc = conn.execute(
                "SELECT id, path, title, loader, size, mtime, status FROM kb_doc WHERE path=?",
                (path,),
            ).fetchone()
            if doc is None:
                return None
            rows = conn.execute(
                "SELECT section_path, page, text FROM kb_chunk WHERE doc_id=? ORDER BY ord",
                (doc["id"],),
            ).fetchall()

        parts: list[str] = []
        for row in rows:
            section = (row["section_path"] or "").strip()
            text = row["text"] or ""
            parts.append(f"## {section}\n{text}" if section else text)
        return {
            "path": doc["path"],
            "title": doc["title"],
            "loader": doc["loader"],
            "size": int(doc["size"]),
            "mtime": float(doc["mtime"]),
            "status": doc["status"],
            "chunk_count": len(rows),
            "text": "\n\n".join(parts),
        }

    def stats(self) -> dict[str, Any]:
        with self._connect() as conn:
            doc_n = conn.execute("SELECT COUNT(*) AS n FROM kb_doc").fetchone()["n"]
            chunk_n = conn.execute("SELECT COUNT(*) AS n FROM kb_chunk").fetchone()["n"]
            last = conn.execute("SELECT MAX(mtime) AS m FROM kb_doc").fetchone()["m"]
        return {
            "total_docs": int(doc_n),
            "total_chunks": int(chunk_n),
            "total_vectors": self._count_vectors(conn),
            "vector_dim": self._vector_dim(conn),
            "last_mtime": float(last or 0),
        }

    def _count_vectors(self, conn: sqlite3.Connection) -> int:
        try:
            return int(
                conn.execute("SELECT COUNT(*) AS n FROM kb_chunk_vec").fetchone()["n"]
            )
        except sqlite3.OperationalError:
            return 0

    def _vector_dim(self, conn: sqlite3.Connection) -> int:
        try:
            row = conn.execute(
                "SELECT dim FROM kb_chunk_vec ORDER BY chunk_id LIMIT 1"
            ).fetchone()
        except sqlite3.OperationalError:
            return 0
        return int(row["dim"]) if row else 0

    def replace_chunks(
        self,
        doc_id: int,
        chunks: Iterable[Chunk],
        *,
        vectors: Optional[list[bytes]] = None,
        vec_dim: int = 0,
    ) -> None:
        """事务内替换 doc 的所有 chunk, 同步写 kb_fts (含 bigram)。

        ``vectors`` 为与 chunks 对齐的 float32 LE 字节串; 缺省或长度不匹配时
        只写 FTS (降级为纯关键词检索)。
        """
        chunks_list = list(chunks)
        with self._lock, self._connect() as conn:
            old_ids = [
                r["id"]
                for r in conn.execute(
                    "SELECT id FROM kb_chunk WHERE doc_id=?", (doc_id,)
                ).fetchall()
            ]
            if old_ids:
                conn.executemany(
                    "DELETE FROM kb_fts WHERE rowid=?",
                    [(cid,) for cid in old_ids],
                )
            conn.execute("DELETE FROM kb_chunk WHERE doc_id=?", (doc_id,))
            write_vec = bool(vectors) and len(vectors) == len(chunks_list)
            for idx, c in enumerate(chunks_list):
                cur = conn.execute(
                    """
                    INSERT INTO kb_chunk(doc_id, section_path, page, ord, text, origin)
                    VALUES(?,?,?,?,?,?)
                    """,
                    (doc_id, c.section_path, c.page, c.ord, c.text, c.origin),
                )
                chunk_id = cur.lastrowid
                fts_text = _build_fts_text(c.section_path or "", c.text)
                conn.execute(
                    "INSERT INTO kb_fts(rowid, chunk_text) VALUES(?, ?)",
                    (chunk_id, fts_text),
                )
                if write_vec:
                    conn.execute(
                        "INSERT INTO kb_chunk_vec(chunk_id, dim, vec) VALUES(?,?,?)",
                        (chunk_id, vec_dim, vectors[idx]),
                    )

    def set_chunk_vectors(
        self,
        doc_id: int,
        chunk_ids: list[int],
        vectors: list[bytes],
        vec_dim: int,
    ) -> None:
        """为已存在的 doc 写入向量 (索引回填用); upsert 语义, 可分批增量调用。"""
        if not chunk_ids or len(chunk_ids) != len(vectors):
            return
        with self._lock, self._connect() as conn:
            conn.executemany(
                "INSERT INTO kb_chunk_vec(chunk_id, dim, vec) VALUES(?,?,?) "
                "ON CONFLICT(chunk_id) DO UPDATE SET dim=excluded.dim, vec=excluded.vec",
                [(cid, vec_dim, vec) for cid, vec in zip(chunk_ids, vectors)],
            )

    def get_chunk_vectors(
        self, *, path_prefix: Optional[str] = None
    ) -> list[dict[str, Any]]:
        """返回全部向量行 (含原文/路径元数据), 供内存余弦检索。"""
        sql = """
            SELECT c.id, c.text, c.section_path, c.page, c.origin, d.path,
                   v.dim, v.vec
            FROM kb_chunk_vec v
            JOIN kb_chunk c ON c.id = v.chunk_id
            JOIN kb_doc   d ON d.id = c.doc_id
        """
        params: list[Any] = []
        pattern = _prefix_pattern(path_prefix)
        if pattern:
            sql += " WHERE d.path LIKE ? ESCAPE '\\'"
            params.append(pattern)
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def get_doc_chunks(self, doc_id: int) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, section_path, page, ord, text, origin "
                "FROM kb_chunk WHERE doc_id=? ORDER BY ord",
                (doc_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def count_doc_vectors(self, doc_id: int) -> int:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM kb_chunk_vec WHERE chunk_id IN "
                "(SELECT id FROM kb_chunk WHERE doc_id=?)",
                (doc_id,),
            ).fetchone()
        return int(row["n"]) if row else 0

    def fts_search(
        self,
        query: str,
        limit: int,
        *,
        interrupt_connection: Optional[sqlite3.Connection] = None,
        path_prefix: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        """query 必须是已经 bigram/token 化后的 FTS5 MATCH 表达式。"""
        conn = interrupt_connection or self._connect()
        own_conn = interrupt_connection is None
        sql = """
            SELECT d.path, c.section_path, c.text, c.page, c.origin,
                   c.id AS chunk_id,
                   bm25(kb_fts) AS score
            FROM kb_fts
            JOIN kb_chunk c ON c.id = kb_fts.rowid
            JOIN kb_doc   d ON d.id = c.doc_id
            WHERE kb_fts MATCH ?
        """
        params: list[Any] = [query]
        pattern = _prefix_pattern(path_prefix)
        if pattern:
            sql += " AND d.path LIKE ? ESCAPE '\\'"
            params.append(pattern)
        sql += " ORDER BY score LIMIT ?"
        params.append(limit)
        try:
            rows = conn.execute(sql, params).fetchall()
            return [dict(r) for r in rows]
        finally:
            if own_conn:
                conn.close()

    def open_connection(self) -> sqlite3.Connection:
        return self._connect()


def _build_fts_text(section_path: str, body: str) -> str:
    """写入 FTS5 前的预处理: section_path + body 均 bigram 化拼接。

    section_path 以空格连接 body, 让标题词和正文都可被检索。
    """
    sp = cjk_bigram_text(section_path or "")
    bd = cjk_bigram_text(body or "")
    if sp and bd:
        return f"{sp}\n{bd}"
    return sp or bd

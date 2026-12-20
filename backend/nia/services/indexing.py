"""异步索引服务 — 采集落库与向量/BM25 索引解耦。

- 采集只负责保存正文并标记 ``index_status='pending'``，索引在后台线程处理；
- 失败记录 ``index_error``，可按单文档或批量只重试失败项；
- 索引写入幂等：``RAGEngine.index_data`` 先删旧向量/BM25 记录再写入，
  重复重试不会产生重复向量；
- 启动时把残留 ``indexing`` 重置为 ``pending`` 并重新入队（进程重启恢复）。
"""

from __future__ import annotations

import logging
import queue
import threading
from typing import Any

from nia.utils.timeutil import utcnow

logger = logging.getLogger(__name__)

_INDEX_SERVICE: "IndexService | None" = None
_SERVICE_LOCK = threading.Lock()


def _get_db():
    from nia.storage.database import get_db

    return get_db()


class IndexService:
    def __init__(self) -> None:
        self._queue: "queue.Queue[str]" = queue.Queue()
        self._pending: set[str] = set()
        self._lock = threading.Lock()
        self._started = False

    def _ensure_worker(self) -> None:
        with self._lock:
            if self._started:
                return
            thread = threading.Thread(target=self._run, name="nia-index-worker", daemon=True)
            thread.start()
            self._started = True

    def _run(self) -> None:
        while True:
            data_id = self._queue.get()
            try:
                self.process_sync(data_id)
            except Exception as e:  # process_sync 已处理业务异常，这里兜底
                logger.warning("index worker error for %s: %s", data_id, e)
            finally:
                with self._lock:
                    self._pending.discard(data_id)
                self._queue.task_done()

    @staticmethod
    def _set_status(data_id: str, status: str, error: str = "") -> None:
        try:
            doc: dict[str, Any] = {"id": data_id, "index_status": status}
            if status == "indexed":
                doc["indexed_at"] = utcnow()
                doc["index_error"] = None
            elif status == "failed":
                doc["index_error"] = (error or "索引构建失败")[:500]
            elif status == "pending":
                doc["index_error"] = None
            _get_db().upsert("crawled_data", doc)
        except Exception as e:
            logger.debug("update index status failed for %s: %s", data_id, e)

    def enqueue(self, data_id: str) -> bool:
        """加入异步索引队列（重复入队去重）；返回是否新入队。"""
        if not data_id:
            return False
        with self._lock:
            if data_id in self._pending:
                return False
            self._pending.add(data_id)
        self._set_status(data_id, "pending")
        self._ensure_worker()
        self._queue.put(data_id)
        return True

    def process_sync(self, data_id: str) -> bool:
        """同步处理一篇文档的索引（worker 与离线测试使用）。返回是否成功。"""
        doc = None
        try:
            doc = _get_db().get("crawled_data", id=data_id)
        except Exception as e:
            logger.warning("index load doc failed for %s: %s", data_id, e)
            self._set_status(data_id, "failed", f"读取文档失败: {e}")
            return False
        if not doc:
            return False
        content = doc.get("content") or ""
        if not content.strip():
            self._set_status(data_id, "failed", "正文为空，无法建立索引")
            return False
        self._set_status(data_id, "indexing")
        try:
            from nia.rag.rag_engine import get_rag_engine

            engine = get_rag_engine()
            engine.index_data(
                url=doc.get("url") or "",
                title=doc.get("title") or "",
                content=content,
                crawled_data_id=data_id,
                project_id=doc.get("project_id") or "default",
            )
            self._set_status(data_id, "indexed")
            return True
        except Exception as e:
            logger.warning("async index failed for %s: %s", data_id, e)
            self._set_status(data_id, "failed", f"检索索引构建失败: {e}")
            return False

    def recover_pending(self) -> int:
        """启动恢复：indexing → pending，并重新排队所有 pending 文档。"""
        try:
            db = _get_db()
            rows = db.list(
                "crawled_data",
                filters={"index_status": ["pending", "indexing"]},
                order_by="created_at",
                limit=500,
                columns=("id", "index_status"),
            )
            if not rows:
                return 0
            for row in rows:
                if row.get("index_status") == "indexing":
                    self._set_status(row["id"], "pending")
                self.enqueue(row["id"])
            logger.info("recovered %d pending index documents", len(rows))
            return len(rows)
        except Exception as e:
            logger.debug("index recovery skipped: %s", e)
            return 0


def get_index_service() -> IndexService:
    global _INDEX_SERVICE
    if _INDEX_SERVICE is not None:
        return _INDEX_SERVICE
    with _SERVICE_LOCK:
        if _INDEX_SERVICE is None:
            _INDEX_SERVICE = IndexService()
        return _INDEX_SERVICE


def reset_index_service() -> None:
    global _INDEX_SERVICE
    with _SERVICE_LOCK:
        _INDEX_SERVICE = None

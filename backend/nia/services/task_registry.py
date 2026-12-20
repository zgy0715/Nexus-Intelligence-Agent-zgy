"""任务注册表 + 幂等键（持久化到 task_queue 表）。

- 每个新任务登记 kind/status/project_id/配置响应，重启后可作为任务索引；
- ``Idempotency-Key`` 重复提交返回原任务响应，不会重复创建/扣费/执行；
- 任务终态同步写回 ``task_queue``。
"""

from __future__ import annotations

import hashlib
import logging
from datetime import datetime

from nia.utils.timeutil import utcnow

logger = logging.getLogger(__name__)


def _get_db():
    from nia.storage.database import get_db

    return get_db()


def normalize_key(kind: str, key: str | None) -> str | None:
    raw = (key or "").strip()
    if not raw:
        return None
    raw = raw[:400]
    return hashlib.sha1(f"{kind}:{raw}".encode("utf-8")).hexdigest()


def _find_by_key(nk: str | None) -> dict | None:
    if not nk:
        return None
    try:
        return _get_db().get("task_queue", idempotency_key=nk)
    except Exception as e:
        logger.debug("idempotency lookup skipped: %s", e)
        return None


def lookup(kind: str, key: str | None) -> dict | None:
    return _find_by_key(normalize_key(kind, key))


def register(
    task_id: str,
    kind: str,
    project_id: str,
    idempotency_key: str | None,
    response: dict,
    status: str = "running",
) -> dict | None:
    """登记任务；若幂等键已存在返回原响应（调用方直接返回它）。"""
    nk = normalize_key(kind, idempotency_key)
    if nk:
        existing = lookup(kind, idempotency_key)
        if existing:
            return _response_of(existing)
    now = utcnow()
    doc = {
        "id": task_id,
        "kind": kind,
        "status": status,
        "project_id": project_id or "default",
        "idempotency_key": nk,
        "attempt": 1,
        "response": response,
        "error": None,
        "created_at": now,
        "updated_at": now,
        "started_at": now if status == "running" else None,
    }
    try:
        _get_db().insert("task_queue", doc)
    except Exception as e:
        if nk:
            existing = _find_by_key(nk)
            if existing:
                return _response_of(existing)
        logger.warning("task registry insert failed for %s: %s", task_id, e)
    return None


def _response_of(row: dict) -> dict:
    resp = row.get("response")
    if isinstance(resp, dict) and resp:
        out = dict(resp)
        out["deduplicated"] = True
        return out
    return {"task_id": row.get("id"), "status": row.get("status"), "deduplicated": True}


def update_status(task_id: str, status: str, error: str = "") -> None:
    doc: dict = {"id": task_id, "status": status, "updated_at": utcnow()}
    if status in ("completed", "partial", "failed", "cancelled", "interrupted"):
        doc["finished_at"] = utcnow()
        if error:
            doc["error"] = error[:500]
    try:
        _get_db().upsert("task_queue", doc)
    except Exception as e:
        logger.debug("task registry update skipped for %s: %s", task_id, e)


def mark_stale_running_interrupted() -> int:
    """进程启动恢复：上次进程遗留的 running 队列行标记为 interrupted。"""
    try:
        db = _get_db()
        rows = db.list("task_queue", filters={"status": ["running", "queued"]}, limit=500, columns=("id", "created_at"))
        count = 0
        for row in rows:
            update_status(row["id"], "interrupted")
            count += 1
        return count
    except Exception as e:
        logger.debug("task registry recovery skipped: %s", e)
        return 0

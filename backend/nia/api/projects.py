"""项目 / 知识库（个人版多主题隔离）API。

个人版边界：单用户部署 + 可选 API Token；同一实例内按项目隔离
采集数据、任务、问答会话、定时任务与主题订阅，不提供多用户注册登录。
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from nia.utils.timeutil import utcnow

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/projects", tags=["projects"])

DEFAULT_PROJECT_ID = "default"
_PROJECT_TABLES = ("crawled_data", "crawl_tasks", "agent_runs", "chat_history", "crawl_schedules", "topics")


def _get_db():
    from nia.storage.database import get_db

    return get_db()


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=None).isoformat()
    return str(value)


def ensure_default_project() -> dict:
    db = _get_db()
    row = db.get("projects", id=DEFAULT_PROJECT_ID)
    if row:
        return row
    now = utcnow()
    row = {
        "id": DEFAULT_PROJECT_ID,
        "name": "默认知识库",
        "description": "默认采集与问答项目",
        "is_default": True,
        "created_at": now,
        "updated_at": now,
    }
    try:
        db.upsert("projects", row)
    except Exception as e:
        logger.warning("ensure default project failed: %s", e)
    return row


def resolve_project_id(request: Request | None = None, explicit: str | None = None) -> str:
    """从显式字段 / X-Project-Id 头 / project_id 查询参数解析项目，默认 default。"""
    pid = explicit
    if not pid and request is not None:
        pid = request.headers.get("x-project-id") or request.query_params.get("project_id")
    pid = (pid or DEFAULT_PROJECT_ID).strip()[:64] or DEFAULT_PROJECT_ID
    return pid


def require_project(project_id: str) -> str:
    """校验项目存在；default 自动创建。"""
    pid = (project_id or DEFAULT_PROJECT_ID).strip() or DEFAULT_PROJECT_ID
    if pid == DEFAULT_PROJECT_ID:
        # 默认项目免查询（保证 MySQL 短暂不可用时默认流程不被拦截；行由启动/列表接口补齐）
        return pid
    try:
        row = _get_db().get("projects", id=pid)
    except Exception as e:
        raise HTTPException(503, "数据库不可用，无法校验项目，请检查 MySQL 连接后重试") from e
    if not row:
        raise HTTPException(404, "项目/知识库不存在，请先在顶部切换或新建知识库")
    return pid


class ProjectCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str = Field("", max_length=500)


class ProjectPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=100)
    description: str | None = Field(None, max_length=500)


def _serialize(row: dict) -> dict:
    out = dict(row)
    out.pop("extra", None)
    for key in ("created_at", "updated_at"):
        out[key] = _iso(out.get(key))
    return out


@router.get("")
async def list_projects():
    def _read():
        ensure_default_project()
        db = _get_db()
        rows = db.list("projects", limit=100)
        rows.sort(key=lambda r: (not bool(r.get("is_default")), str(r.get("created_at") or "")))
        counts = {}
        for table in ("crawled_data", "chat_history", "crawl_tasks"):
            try:
                counts[table] = db.count(table)
            except Exception:
                counts[table] = 0
        return rows, counts

    try:
        rows, counts = await asyncio.to_thread(_read)
    except Exception as e:
        logger.warning("list projects failed: %s", e)
        raise HTTPException(503, "数据库不可用，无法读取项目列表，请检查 MySQL 连接后重试") from e
    return {"projects": [_serialize(r) for r in rows], "default_id": DEFAULT_PROJECT_ID, "counts": counts}


@router.post("")
async def create_project(req: ProjectCreate):
    pid = uuid.uuid4().hex[:16]
    now = utcnow()
    doc = {
        "id": pid,
        "name": req.name.strip(),
        "description": req.description.strip(),
        "is_default": False,
        "created_at": now,
        "updated_at": now,
    }

    def _write():
        ensure_default_project()
        _get_db().insert("projects", doc)

    try:
        await asyncio.to_thread(_write)
    except Exception as e:
        logger.warning("create project failed: %s", e)
        raise HTTPException(503, "数据库不可用，无法创建项目") from e
    return _serialize(doc)


@router.patch("/{project_id}")
async def update_project(project_id: str, req: ProjectPatch):
    def _update():
        db = _get_db()
        row = db.get("projects", id=project_id)
        if not row:
            return None
        patch: dict = {"id": project_id, "updated_at": utcnow()}
        if req.name is not None:
            patch["name"] = req.name.strip()
        if req.description is not None:
            patch["description"] = req.description.strip()
        db.upsert("projects", patch)
        return db.get("projects", id=project_id)

    try:
        row = await asyncio.to_thread(_update)
    except Exception as e:
        raise HTTPException(503, "数据库不可用，无法更新项目") from e
    if not row:
        raise HTTPException(404, "项目不存在")
    return _serialize(row)


@router.delete("/{project_id}")
async def delete_project(project_id: str):
    if project_id == DEFAULT_PROJECT_ID:
        raise HTTPException(409, "默认知识库不能删除")

    def _delete():
        db = _get_db()
        row = db.get("projects", id=project_id)
        if not row:
            return "missing"
        for table in _PROJECT_TABLES:
            try:
                if db.count(table, filters={"project_id": project_id}) > 0:
                    return f"nonempty:{table}"
            except Exception:
                continue
        db.delete("projects", filters={"id": project_id})
        return "ok"

    try:
        res = await asyncio.to_thread(_delete)
    except Exception as e:
        raise HTTPException(503, "数据库不可用，无法删除项目") from e
    if res == "missing":
        raise HTTPException(404, "项目不存在")
    if res.startswith("nonempty:"):
        raise HTTPException(409, "项目内仍有数据（文档/任务/会话/定时/主题），请先清空后再删除")
    return {"message": "已删除", "id": project_id}

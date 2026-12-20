"""统一任务读模型 — 任务中心、任务详情与恢复/重试入口。

把三类采集任务统一为同一份视图：
- ``agent``：自主 Agent 运行（``agent_runs``，报告/发现长期保存）
- ``batch``：批量 / 整站爬取（``crawl_tasks``）
- ``single``：单页爬取（``crawl_tasks``）

职责边界：只做查询聚合、状态归一化、事件分页与按原配置重试；
执行仍由现有内存任务 + 线程/协程模型承担（独立 worker 队列属于后续阶段）。
数据库状态为"运行中"但本进程已没有对应运行实例时，统一显示为 ``interrupted``，
避免刷新/重启后界面永远停在"运行中"。
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from nia.api.projects import resolve_project_id, require_project

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/tasks", tags=["tasks"])

_EVENT_RETENTION_HOURS = 24
_ACTIVE = {"running", "queued"}
_TERMINAL = {"completed", "partial", "failed", "cancelled", "interrupted"}

_AGENT_STATUS = {
    "running": "running",
    "finished": "completed",
    "budget_exhausted": "partial",
    "no_progress": "partial",
    "partial": "partial",
    "cancelled": "cancelled",
    "error": "failed",
}
_CRAWL_STATUS = {
    "queued": "queued",
    "running": "running",
    "completed": "completed",
    "partial": "partial",
    "failed": "failed",
    "cancelled": "cancelled",
}


# ── 基础工具 ────────────────────────────────────────────────────────


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=None).isoformat()
    return str(value)


def _get_db():
    from nia.storage.database import get_db

    return get_db()


def _crawl_kind(doc: dict) -> str:
    """批量 / 单页任务共用 crawl_tasks；旧数据没有 kind 字段时按历史特征推断。"""
    kind = doc.get("kind")
    if kind in ("batch", "single", "schedule"):
        return kind
    if "stats" in doc or "max_pages" in doc or "seeds" in doc or str(doc.get("message") or "").startswith("批量爬取"):
        return "batch"
    return "single"


def _live_for(kind: str, task_id: str) -> Any:
    from nia.api import agent as agent_api
    from nia.api import crawl as crawl_api

    if kind == "agent":
        return agent_api._runs.get(task_id)
    if kind == "batch":
        return crawl_api._batches.get(task_id)
    if kind == "single":
        return crawl_api._tasks.get(task_id)
    return None


def _live_active(kind: str, live: Any) -> bool:
    if live is None:
        return False
    if kind == "agent":
        return not live.finished
    if kind == "batch":
        return live.get("status") not in ("completed", "partial", "failed", "cancelled")
    if kind == "single":
        return live.get("status") in _ACTIVE
    return False


def _effective_status(kind: str, raw: str | None, live: Any) -> str:
    raw = raw or ""
    if kind == "agent":
        if live is not None and not live.finished:
            return "running"
        if live is not None and live.finished and live.state.status:
            raw = live.state.status
        mapped = _AGENT_STATUS.get(raw, raw or "interrupted")
    else:
        if live is not None:
            live_status = live.get("status")
            if live_status and (_live_active(kind, live) or live_status in _CRAWL_STATUS):
                raw = live_status
        mapped = _CRAWL_STATUS.get(raw, raw or "interrupted")
    if mapped in _ACTIVE and not _live_active(kind, live):
        return "interrupted"
    return mapped


# ── 快照归一化 ──────────────────────────────────────────────────────


def _live_doc(kind: str, live: Any, task_id: str) -> dict:
    """把内存中的运行态转成与数据库行同构的快照（字段取最新值）。"""
    if kind == "agent":
        doc = live.state.to_dict()
        doc["task_id"] = task_id
        doc.setdefault("created_at", doc.get("created_at"))
        return doc
    if kind == "batch":
        events = live.get("events") or []
        stats = dict(live.get("stats") or {})
        if not stats:
            stats = {
                "pages_crawled": sum(1 for e in events if e.get("event") == "page"),
                "findings": sum(1 for e in events if e.get("event") == "finding"),
                "page_errors": sum(1 for e in events if e.get("event") == "page_error"),
                "storage_errors": sum(1 for e in events if e.get("event") == "storage_error"),
                "index_errors": sum(1 for e in events if e.get("event") == "index_error"),
                "extraction_errors": sum(1 for e in events if e.get("event") == "extraction_error"),
            }
        cfg = live.get("config") or {}
        return {
            "task_id": task_id,
            "kind": live.get("kind") or "batch",
            "status": live.get("status") or "running",
            "created_at": live.get("created_at"),
            "seeds": cfg.get("seeds") or live.get("seeds") or [],
            **cfg,
            "config": cfg,
            "stats": stats,
        }
    # single
    return dict(live)


def _db_lookup(task_id: str) -> tuple[str | None, dict | None]:
    db = _get_db()
    doc = db.get("agent_runs", run_id=task_id)
    if doc:
        return "agent", doc
    doc = db.get("crawl_tasks", task_id=task_id)
    if doc:
        return _crawl_kind(doc), doc
    return None, None


async def _resolve_task(task_id: str) -> tuple[str | None, Any, dict | None]:
    """按内存优先、数据库兜底的顺序找到任务。返回 (kind, live, snapshot_doc)。"""
    from nia.api import agent as agent_api
    from nia.api import crawl as crawl_api

    run = agent_api._runs.get(task_id)
    if run is not None:
        return "agent", run, _live_doc("agent", run, task_id)
    batch = crawl_api._batches.get(task_id)
    if batch is not None:
        return "batch", batch, _live_doc("batch", batch, task_id)
    single = crawl_api._tasks.get(task_id)
    if single is not None:
        kind = "batch" if _crawl_kind(single) == "batch" else "single"
        return kind, single, _live_doc(kind, single, task_id)

    try:
        kind, doc = await asyncio.to_thread(_db_lookup, task_id)
    except Exception as e:
        logger.error("task lookup failed: %s", e)
        raise HTTPException(503, "数据库不可用，无法读取任务，请检查 MySQL 连接后重试") from e
    if kind is None or doc is None:
        raise HTTPException(404, "任务不存在")
    return kind, None, doc


async def _scoped_task(task_id: str, request: Request) -> tuple[str, str, Any, dict]:
    """按当前项目解析任务并校验归属，避免切到 A 知识库后按 ID 读到 B 知识库的任务。

    列表端点已经按项目过滤，详情/事件/取消/重试必须同口径；不匹配时统一回
    404「任务不存在」，不泄露其它项目任务的存在性。
    """
    pid = resolve_project_id(request)
    require_project(pid)
    kind, live, doc = await _resolve_task(task_id)
    if kind is None or doc is None:
        raise HTTPException(404, "任务不存在")
    owner = str(_detail(kind, doc, live).get("project_id") or "default")
    if owner != pid:
        raise HTTPException(404, "任务不存在")
    return pid, kind, live, doc


def _agent_config(doc: dict) -> dict:
    cfg = doc.get("task_config")
    if not isinstance(cfg, dict):
        cfg = {}
    seeds = cfg.get("seeds") if cfg.get("seeds") is not None else doc.get("seeds")
    return {
        "goal": cfg.get("goal") or doc.get("goal") or "",
        "seeds": list(seeds or []),
        "max_pages": cfg.get("max_pages"),
        "max_depth": cfg.get("max_depth"),
        "use_js": bool(cfg.get("use_js", False)),
        "retry_of": cfg.get("retry_of") or doc.get("retry_of"),
        "project_id": cfg.get("project_id") or doc.get("project_id") or "default",
    }


def _batch_config(doc: dict) -> dict:
    cfg = doc.get("config") if isinstance(doc.get("config"), dict) else {}
    merged = {**cfg, **{k: doc.get(k) for k in ("seeds", "instruction", "use_js", "max_depth", "max_pages", "same_domain_only", "retry_of", "project_id", "schema") if doc.get(k) is not None}}
    seeds = merged.get("seeds")
    if not seeds and doc.get("url"):
        seeds = [doc["url"]]
    return {
        "seeds": list(seeds or []),
        "instruction": merged.get("instruction") or "",
        "use_js": bool(merged.get("use_js", False)),
        "max_depth": int(merged.get("max_depth") or 0),
        "max_pages": int(merged.get("max_pages") or 20),
        "same_domain_only": bool(merged.get("same_domain_only", True)),
        "retry_of": merged.get("retry_of"),
        "project_id": merged.get("project_id") or "default",
        "schema": list(merged.get("schema") or []),
    }


def _single_config(doc: dict) -> dict:
    return {
        "url": doc.get("url") or "",
        "instruction": doc.get("instruction") or "",
        "use_js": bool(doc.get("use_js", False)),
        "retry_of": doc.get("retry_of"),
        "project_id": doc.get("project_id") or "default",
    }


def _config_of(kind: str, doc: dict) -> dict:
    if kind == "agent":
        return _agent_config(doc)
    if kind in ("batch", "schedule"):
        return _batch_config(doc)
    return _single_config(doc)


def _batch_summary(stats: dict) -> dict:
    return {
        "pages_crawled": int(stats.get("pages_crawled", 0) or 0),
        "findings": int(stats.get("findings", 0) or 0),
        "pages_stored": int(stats.get("pages_stored", 0) or 0),
        "pages_indexed": int(stats.get("pages_indexed", 0) or 0),
        "storage_errors": int(stats.get("storage_errors", 0) or 0),
        "index_errors": int(stats.get("index_errors", 0) or 0),
        "extraction_errors": int(stats.get("extraction_errors", 0) or 0),
        "page_errors": int(stats.get("page_errors", 0) or 0),
        "duplicates": int(stats.get("duplicates", 0) or 0),
        "elapsed": float(stats.get("elapsed", 0) or 0),
    }


def _detail(kind: str, doc: dict, live: Any) -> dict:
    task_id = str(doc.get("run_id") or doc.get("task_id") or "")
    streaming = _live_active(kind, live)

    if kind == "agent":
        raw = live.state.status if (live is not None and not live.finished) else (doc.get("status") or "running")
        status = _effective_status("agent", raw, live)
        findings = doc.get("findings") or []
        usage = doc.get("usage") or {}
        finding_count = doc.get("finding_count")
        config = _agent_config(doc)
        return {
            "id": task_id,
            "kind": "agent",
            "project_id": config.get("project_id") or doc.get("project_id") or "default",
            "status": status,
            "raw_status": raw,
            "title": doc.get("goal") or config.get("goal") or "",
            "created_at": _iso(doc.get("created_at")),
            "finished_at": _iso(doc.get("finished_at")) if status in _TERMINAL else None,
            "config": config,
            "summary": {
                "pages_used": int(doc.get("pages_used") or 0),
                "steps_used": int(doc.get("steps_used") or 0),
                "finding_count": int(finding_count if finding_count is not None else len(findings)),
                "storage_errors": int(doc.get("storage_errors") or 0),
                "index_errors": int(doc.get("index_errors") or 0),
                "usage": usage,
            },
            "report": doc.get("report") or "",
            "findings": findings,
            "message": "",
            "error": doc.get("error") or "",
            "events": {"streaming": streaming, "retention_hours": _EVENT_RETENTION_HOURS},
            "can_cancel": streaming,
            "can_retry": status in _TERMINAL,
            "retry_of": config.get("retry_of"),
        }

    if kind in ("batch", "schedule"):
        raw = (live.get("status") if live is not None else None) or doc.get("status") or "running"
        status = _effective_status("batch", raw, live)
        config = _batch_config(doc)
        stats = doc.get("stats") if isinstance(doc.get("stats"), dict) else {}
        title = config.get("instruction") or (config["seeds"][0] if config.get("seeds") else "批量爬取")
        return {
            "id": task_id,
            "kind": kind,
            "project_id": config.get("project_id") or doc.get("project_id") or "default",
            "status": status,
            "raw_status": raw,
            "title": title,
            "created_at": _iso(doc.get("created_at")),
            "finished_at": _iso(doc.get("finished_at")) if status in _TERMINAL else None,
            "config": config,
            "summary": _batch_summary(stats),
            "report": "",
            "findings": [],
            "message": doc.get("message") or "",
            "error": doc.get("error") or "",
            "events": {"streaming": streaming, "retention_hours": _EVENT_RETENTION_HOURS},
            "can_cancel": streaming,
            "can_retry": status in _TERMINAL,
            "retry_of": config.get("retry_of"),
        }

    # single
    raw = (live.get("status") if live is not None else None) or doc.get("status") or "queued"
    status = _effective_status("single", raw, live)
    config = _single_config(doc)
    return {
        "id": task_id,
        "kind": "single",
        "project_id": config.get("project_id") or doc.get("project_id") or "default",
        "status": status,
        "raw_status": raw,
        "title": doc.get("title") or config.get("url") or "",
        "created_at": _iso(doc.get("created_at")),
        "finished_at": _iso(doc.get("finished_at")) if status in _TERMINAL else None,
        "config": config,
        "summary": {
            "progress": int(doc.get("progress") or 0),
            "domain": doc.get("domain") or "",
            "extraction_method": doc.get("extraction_method") or "",
            "data_id": doc.get("data_id") or "",
        },
        "report": "",
        "findings": [],
        "message": doc.get("message") or "",
        "error": doc.get("error") or "",
        "events": {"streaming": streaming, "retention_hours": _EVENT_RETENTION_HOURS},
        "can_cancel": streaming,
        "can_retry": status in _TERMINAL,
        "retry_of": config.get("retry_of"),
        "_extracted_data": doc.get("extracted_data") or {},
    }


# ── 端点 ────────────────────────────────────────────────────────────


@router.get("")
async def list_tasks(
    request: Request,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    kind: str | None = Query(None, pattern="^(agent|batch|single|schedule)$"),
    status: str | None = Query(None, pattern="^(running|queued|completed|partial|failed|cancelled|interrupted)$"),
    project_id: str | None = Query(None),
):
    """统一任务列表（Agent / 批量 / 单页），按创建时间倒序，按项目隔离。"""
    fetch_n = offset + limit + 1
    pid = resolve_project_id(request, project_id)

    def _load() -> tuple[list[dict], list[dict]]:
        db = _get_db()
        agents: list[dict] = []
        crawls: list[dict] = []
        if kind in (None, "agent"):
            agents = db.list(
                "agent_runs", filters={"project_id": pid}, order_by="created_at",
                limit=fetch_n, exclude=("report", "findings"),
            )
        if kind in (None, "batch", "single"):
            crawls = db.list(
                "crawl_tasks", filters={"project_id": pid}, order_by="created_at",
                limit=fetch_n, exclude=("history", "events"),
            )
        return agents, crawls

    try:
        agents, crawls = await asyncio.to_thread(_load)
    except Exception as e:
        logger.error("list tasks failed: %s", e)
        raise HTTPException(503, "数据库不可用，无法读取任务列表，请检查 MySQL 连接后重试") from e

    items: list[dict] = []
    from nia.api import agent as agent_api
    from nia.api import crawl as crawl_api

    for doc in agents:
        run_id = str(doc.get("run_id") or "")
        live = agent_api._runs.get(run_id)
        if live is not None:
            doc = _live_doc("agent", live, run_id)
            live = live
        items.append(_detail("agent", doc, live))

    for doc in crawls:
        task_id = str(doc.get("task_id") or "")
        inferred = _crawl_kind(doc)
        if kind and inferred != kind:
            continue
        live = crawl_api._batches.get(task_id) or crawl_api._tasks.get(task_id)
        if live is not None:
            doc = _live_doc(inferred, live, task_id)
        items.append(_detail(inferred, doc, live))

    items.sort(key=lambda t: t.get("created_at") or "", reverse=True)
    if status:
        items = [t for t in items if t.get("status") == status]

    page = items[offset: offset + limit]
    # 列表项不携带大字段（报告正文、发现明细在详情接口提供）
    light = []
    for item in page:
        row = dict(item)
        row.pop("report", None)
        row.pop("findings", None)
        row.pop("_extracted_data", None)
        light.append(row)
    return {"tasks": light, "has_more": len(items) > offset + limit, "offset": offset, "limit": limit}


@router.get("/{task_id}")
async def get_task(task_id: str, request: Request):
    """统一任务详情：状态、配置、统计、报告/发现（Agent）与事件流状态。"""
    _, kind, live, doc = await _scoped_task(task_id, request)
    detail = _detail(kind, doc, live)
    if kind == "single":
        detail["extracted_data"] = detail.pop("_extracted_data", {})
    return detail


@router.get("/{task_id}/events")
async def get_task_events(
    task_id: str,
    request: Request,
    after: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
):
    """统一事件回放（分页）。

    事件（Agent 事件流 / 批量实时事件 / 单页进度历史）属于短周期数据：
    Agent 事件默认保留 24 小时，批量事件仅在进程内存中保留。过期后返回
    ``events_expired=true`` 与可用的任务快照/摘要（Agent 还会带保存的报告），
    不会让界面停在"运行中"。
    """
    _, kind, live, doc = await _scoped_task(task_id, request)

    detail = _detail(kind, doc, live)
    status = detail["status"]
    finished = status in _TERMINAL

    if kind == "agent":
        from nia.api import agent as agent_api

        payload = await agent_api.replay_agent_events(run_id=task_id, after=after, limit=limit)
        payload["kind"] = "agent"
        payload["status"] = status
        payload["finished"] = finished
        if status == "interrupted":
            payload["message"] = "后端已重启，该任务的运行实例已中断；事件回放不可用，可重试任务"
            payload["events_expired"] = not payload.get("events_available")
        return payload

    if kind in ("batch", "schedule"):
        if live is not None:
            raw_events = [e for e in (live.get("events") or []) if int(e.get("seq", 0)) > after and e.get("event") != "_eof"]
            page = raw_events[:limit]
            first_seq = next((int(e.get("seq", 0)) for e in (live.get("events") or []) if e.get("event") != "_eof"), None)
            dropped = int(live.get("dropped") or 0)
            incomplete = bool(dropped or (first_seq is not None and after < first_seq - 1))
            return {
                "task_id": task_id,
                "kind": "batch",
                "status": status,
                "finished": finished,
                "events": page,
                "next_after": int(page[-1]["seq"]) if page else after,
                "has_more": len(raw_events) > limit,
                "events_available": True,
                "events_expired": False,
                "incomplete": incomplete,
                "message": "部分早期事件已被环形缓冲裁剪，统计与最终状态不受影响" if incomplete else "",
                "snapshot": None,
            }
        return {
            "task_id": task_id,
            "kind": kind,
            "status": status,
            "finished": finished,
            "events": [],
            "next_after": after,
            "has_more": False,
            "events_available": False,
            "events_expired": True,
            "incomplete": True,
            "message": "实时任务事件仅在进程内存保留，重启或清理后不可回放；已恢复任务状态与统计快照。",
            "snapshot": {
                "status": doc.get("status") or "",
                "message": doc.get("message") or "",
                "stats": doc.get("stats") or {},
            },
        }

    # single
    if live is not None:
        history = list(live.get("history") or [])
        events = [
            {"seq": i + 1, "event": h.get("step") or "progress", **{k: v for k, v in h.items() if k != "step"}}
            for i, h in enumerate(history)
            if i + 1 > after
        ]
        page = events[:limit]
        return {
            "task_id": task_id,
            "kind": "single",
            "status": status,
            "finished": finished,
            "events": page,
            "next_after": int(page[-1]["seq"]) if page else after,
            "has_more": len(events) > limit,
            "events_available": True,
            "events_expired": False,
            "incomplete": False,
            "message": "",
            "snapshot": None,
        }
    return {
        "task_id": task_id,
        "kind": "single",
        "status": status,
        "finished": finished,
        "events": [],
        "next_after": after,
        "has_more": False,
        "events_available": False,
        "events_expired": True,
        "incomplete": True,
        "message": "单页任务的进度事件未持久化；已恢复保存的任务状态。",
        "snapshot": {
            "status": doc.get("status") or "",
            "title": doc.get("title") or "",
            "message": doc.get("message") or "",
            "error": doc.get("error") or "",
            "progress": doc.get("progress") or 0,
        },
    }


@router.post("/{task_id}/cancel")
async def cancel_task(task_id: str, request: Request):
    """统一取消入口：Agent 协作式取消、批量任务下一检查点取消、单页步骤间取消。"""
    _, kind, live, doc = await _scoped_task(task_id, request)
    status = _effective_status(kind, doc.get("status"), live)
    if status not in _ACTIVE:
        return {"message": f"任务已结束（{status}），无需取消", "status": status}
    if kind == "agent":
        if live is None:
            raise HTTPException(409, "任务运行实例不在当前进程，无法取消")
        live.state.cancel()
        return {"message": "已请求取消，Agent 将尽快收尾汇总", "status": "cancelling"}
    if kind == "batch":
        if live is None:
            raise HTTPException(409, "任务运行实例不在当前进程，无法取消")
        live["cancel_requested"] = True
        return {"message": "已请求取消，批量任务将在当前批次结束后停止", "status": "cancelling"}
    # single
    from nia.api import crawl as crawl_api

    t = crawl_api._tasks.get(task_id)
    if t is None:
        raise HTTPException(409, "任务运行实例不在当前进程，无法取消")
    t["cancel_requested"] = True
    return {"message": "已请求取消，将在当前步骤结束后停止", "status": "cancelling"}


@router.post("/{task_id}/retry")
async def retry_task(task_id: str, request: Request):
    """按原任务保存的配置创建一个新任务（不覆盖原记录，新任务记录 retry_of）。"""
    _, kind, live, doc = await _scoped_task(task_id, request)
    status = _effective_status(kind, doc.get("status"), live)
    if status in _ACTIVE:
        raise HTTPException(409, "任务仍在运行，结束或中断后才能重试")
    cfg = _config_of(kind, doc)

    if kind == "agent":
        if not cfg.get("goal") or not cfg.get("seeds"):
            raise HTTPException(409, "原任务缺少可重试的配置（可能由旧版本创建），请手动重新创建")
        from nia.api import agent as agent_api

        req = agent_api.AgentRequest(
            goal=cfg["goal"],
            seeds=cfg["seeds"],
            max_pages=cfg.get("max_pages") or None,
            max_depth=cfg.get("max_depth") if cfg.get("max_depth") is not None else None,
            use_js=bool(cfg.get("use_js")),
            retry_of=task_id,
            project_id=cfg.get("project_id") or "default",
        )
        res = await agent_api.start_agent(req)
        return {"task_id": res["run_id"], "kind": "agent", "status": "running", "retry_of": task_id}

    if kind == "batch":
        if not cfg.get("seeds"):
            raise HTTPException(409, "原任务缺少可重试的配置（可能由旧版本创建），请手动重新创建")
        from nia.api import crawl as crawl_api

        req = crawl_api.BatchCrawlRequest(
            seeds=cfg["seeds"],
            instruction=cfg.get("instruction") or "",
            use_js=bool(cfg.get("use_js")),
            max_depth=int(cfg.get("max_depth") or 0),
            max_pages=int(cfg.get("max_pages") or 20),
            same_domain_only=bool(cfg.get("same_domain_only", True)),
            retry_of=task_id,
            project_id=cfg.get("project_id") or "default",
            schema=list(cfg.get("schema") or []),
        )
        res = await crawl_api.create_batch_crawl(req)
        return {"task_id": res["task_id"], "kind": "batch", "status": res.get("status", "running"), "retry_of": task_id}

    if not cfg.get("url") or not cfg.get("instruction"):
        raise HTTPException(409, "原任务缺少可重试的配置（可能由旧版本创建），请手动重新创建")
    from nia.api import crawl as crawl_api

    req = crawl_api.CrawlRequest(
        url=cfg["url"],
        instruction=cfg["instruction"],
        use_js=bool(cfg.get("use_js")),
        retry_of=task_id,
        project_id=cfg.get("project_id") or "default",
    )
    res = await crawl_api.create_crawl_task(req)
    return {"task_id": res["task_id"], "kind": "single", "status": res.get("status", "queued"), "retry_of": task_id}

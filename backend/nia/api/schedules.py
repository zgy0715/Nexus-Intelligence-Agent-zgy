"""定时采集 API + 进程内调度器。

调度器每 30s 扫描到期任务（next_run_at <= now 且 enabled），到期即跑一次
CrawlEngine；页面经 crawl._persist_page 落库 + 索引 + 变更检测。
单进程内存调度（与任务状态同生命周期），重启后按 next_run_at 自动恢复节奏。
"""

import asyncio
import logging
import uuid
from datetime import timedelta

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.exc import SQLAlchemyError

from nia.storage.database import get_db
from nia.utils.timeutil import utcnow
from nia.utils.url_safety import is_safe_url
from nia.api.prerequisites import require_llm_configured
from nia.api.projects import resolve_project_id, require_project
from nia.services import slots

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/schedules", tags=["schedules"])

_TICK_SECONDS = 30.0
_running: set[str] = set()


async def _run_db(fn):
    try:
        return await asyncio.to_thread(fn)
    except SQLAlchemyError as e:
        logger.warning("schedule database operation failed: %s", e)
        raise HTTPException(503, "数据库不可用，请检查 MySQL 连接后重试") from e


class ScheduleRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    seeds: list[str]
    instruction: str = Field("", max_length=2000)
    interval_minutes: int = Field(60, ge=5, le=10080)
    max_depth: int = Field(0, ge=0, le=5)
    max_pages: int = Field(20, ge=1, le=500)
    same_domain_only: bool = True
    use_js: bool = False
    enabled: bool = True
    project_id: str | None = Field(default=None, max_length=64)

    @field_validator("seeds")
    @classmethod
    def _seeds(cls, v: list[str]) -> list[str]:
        cleaned = []
        for s in v or []:
            s = (s or "").strip()
            if not s:
                continue
            # resolve=True 与 crawl/agent 入口一致：域名解析结果也过内网检查
            ok, reason = is_safe_url(s, resolve=True)
            if not ok:
                raise ValueError(f"URL 不合法（{reason}）: {s}")
            if s not in cleaned:  # 去重，与其他入口保持一致
                cleaned.append(s)
        if not cleaned:
            raise ValueError("至少需要一个有效的 URL")
        if len(cleaned) > 10:
            raise ValueError("URL 最多 10 个")
        return cleaned


class SchedulePatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=100)
    instruction: str | None = Field(None, max_length=2000)
    interval_minutes: int | None = Field(None, ge=5, le=10080)
    max_depth: int | None = Field(None, ge=0, le=5)
    max_pages: int | None = Field(None, ge=1, le=500)
    enabled: bool | None = None


def _serialize(doc: dict) -> dict:
    out = dict(doc)
    for key in ("last_run_at", "next_run_at", "created_at"):
        if out.get(key) is not None:
            out[key] = out[key].isoformat()
    return out


@router.get("")
async def list_schedules(request: Request, project_id: str | None = None):
    pid = resolve_project_id(request, project_id)

    def _read():
        return [_serialize(d) for d in get_db().list("crawl_schedules", filters={"project_id": pid}, order_by="created_at", limit=100)]

    try:
        return {"schedules": await asyncio.get_running_loop().run_in_executor(None, _read)}
    except Exception as e:
        logger.warning(f"list schedules failed: {e}")
        raise HTTPException(503, "无法读取定时任务，请检查 MySQL 连接后重试") from e


@router.post("")
async def create_schedule(req: ScheduleRequest, request: Request = None):
    if req.instruction.strip():
        require_llm_configured()
    pid = require_project(resolve_project_id(request, req.project_id))
    req.project_id = pid
    doc = {
        "id": uuid.uuid4().hex,
        **req.model_dump(),
        "project_id": pid,
        "last_run_at": None,
        "next_run_at": utcnow(),  # 创建后立即跑首轮
        "last_status": "",
        "created_at": utcnow(),
    }

    def _write():
        get_db().insert("crawl_schedules", doc)

    await _run_db(_write)
    return _serialize(doc)


@router.patch("/{schedule_id}")
async def update_schedule(schedule_id: str, req: SchedulePatch, request: Request = None):
    pid = resolve_project_id(request)

    def _update():
        db = get_db()
        doc = db.get("crawl_schedules", id=schedule_id)
        if doc and (doc.get("project_id") or "default") != pid:
            return None
        if not doc:
            return None
        patch = {k: v for k, v in req.model_dump().items() if v is not None}
        if "interval_minutes" in patch:
            base = doc.get("last_run_at") or utcnow()
            patch["next_run_at"] = base + timedelta(minutes=patch["interval_minutes"])
        if patch:
            db.upsert("crawl_schedules", {"id": schedule_id, **patch})
        return _serialize(db.get("crawl_schedules", id=schedule_id))

    updated = await _run_db(_update)
    if updated is None:
        raise HTTPException(404, "定时任务不存在")
    return updated


@router.delete("/{schedule_id}")
async def delete_schedule(schedule_id: str, request: Request = None):
    pid = resolve_project_id(request)

    def _delete():
        db = get_db()
        doc = db.get("crawl_schedules", id=schedule_id)
        if not doc or (doc.get("project_id") or "default") != pid:
            return 0
        return db.delete("crawl_schedules", filters={"id": schedule_id})

    deleted = await _run_db(_delete)
    if not deleted:
        raise HTTPException(404, "定时任务不存在")
    return {"message": "已删除"}


@router.post("/{schedule_id}/run")
async def run_schedule_now(schedule_id: str, request: Request = None):
    pid = resolve_project_id(request)

    def _read():
        doc = get_db().get("crawl_schedules", id=schedule_id)
        if doc and (doc.get("project_id") or "default") != pid:
            return None
        return doc

    doc = await _run_db(_read)
    if not doc:
        raise HTTPException(404, "定时任务不存在")
    if schedule_id in _running:
        raise HTTPException(429, "该任务正在运行中")
    if not slots.try_acquire():
        raise HTTPException(429, f"同时运行的任务已达上限（{slots.limit()}），请稍后再试")
    run_id = uuid.uuid4().hex
    asyncio.create_task(_run_schedule(doc, pre_acquired=True, task_id=run_id))
    return {"message": "已触发立即执行", "task_id": run_id}


# ── 调度器 ────────────────────────────────────────────────────────


async def _run_schedule(doc: dict, pre_acquired: bool = False, task_id: str | None = None) -> None:
    from nia.api.crawl import PageSink
    from nia.crawler import CrawlConfig, CrawlEngine

    schedule_id = doc["id"]
    if schedule_id in _running:
        if pre_acquired:
            slots.release()
        return
    if not pre_acquired and not slots.try_acquire():
        logger.info("schedule %s skipped: global task budget full", schedule_id)
        return
    _running.add(schedule_id)
    run_id = task_id or uuid.uuid4().hex
    project_id = doc.get("project_id") or "default"
    loop = asyncio.get_running_loop()
    status = "completed"
    stats: dict = {}
    created_at = utcnow()
    started_at_iso = created_at.isoformat()
    try:
        cfg = CrawlConfig(
            max_depth=doc.get("max_depth") or 0,
            max_pages=doc.get("max_pages") or 20,
            same_domain_only=bool(doc.get("same_domain_only", True)),
            use_js=bool(doc.get("use_js")),
            html_cache_ttl=0,
        )
        if doc.get("instruction"):
            require_llm_configured()
        seeds = list(doc.get("seeds") or [])
        feeds = list(doc.get("feeds") or [])
        if feeds:
            from nia.crawler.rss import fetch_feed_links
            for feed in feeds[:5]:
                items = await asyncio.to_thread(fetch_feed_links, feed, 5)
                for item in items:
                    if item["url"] not in seeds:
                        seeds.append(item["url"])
        if not seeds:
            raise RuntimeError("没有可抓取的来源 URL（RSS 解析为空或未配置网页来源）")
        sink = PageSink(run_id, "schedule", project_id=project_id)

        result = await CrawlEngine(cfg).crawl(
            seeds, doc.get("instruction") or "",
            on_page=sink.on_page, on_finding=sink.on_finding,
        )
        status = result["status"]
        stats = result.get("stats") or {}
        logger.info("schedule %s run done: %s pages", schedule_id, stats.get("pages_crawled", 0))
        # 主题订阅：生成变化报告
        if doc.get("topic_id"):
            try:
                from nia.api.topics import maybe_generate_topic_report
                await maybe_generate_topic_report(doc["topic_id"], project_id, run_id, since=created_at)
            except Exception as e:
                logger.warning("topic report generation failed for %s: %s", schedule_id, e)
    except Exception as e:
        status = "failed"
        stats = {"error": str(e)[:300]}
        logger.warning(f"schedule {schedule_id} run failed: {e}")
    finally:
        _running.discard(schedule_id)
        slots.release()

        def _finish():
            db = get_db()
            try:
                db.upsert("crawl_tasks", {
                    "task_id": run_id,
                    "kind": "schedule",
                    "url": (doc.get("seeds") or [""])[0],
                    "seeds": list(doc.get("seeds") or []),
                    "instruction": doc.get("instruction") or "",
                    "status": status,
                    "progress": 100,
                    "step": "done",
                    "message": f"定时采集：{stats.get('pages_crawled', 0)} 页 / {stats.get('findings', 0)} 发现",
                    "stats": stats,
                    "schedule_id": schedule_id,
                    "topic_id": doc.get("topic_id"),
                    "project_id": project_id,
                    "domain": (doc.get("seeds") or [""])[0].split("/")[2] if len((doc.get("seeds") or [""])[0].split("/")) > 2 else "",
                    "crawl_time_ms": int(float(stats.get("elapsed") or 0) * 1000),
                    "created_at": started_at_iso,
                    "finished_at": utcnow().isoformat(),
                })
            except Exception as e2:
                logger.warning(f"persist schedule run failed: {e2}")
            db.upsert("crawl_schedules", {
                "id": schedule_id, "last_status": status, "last_run_at": utcnow(),
            })

        try:
            await loop.run_in_executor(None, _finish)
        except Exception as e:
            logger.warning(f"schedule {schedule_id} status write failed: {e}")


async def _tick() -> None:
    def _due():
        db = get_db()
        now = utcnow()
        due = []
        for row in db.list("crawl_schedules", filters={"enabled": True}, limit=100):
            nxt = row.get("next_run_at")
            if nxt is not None and nxt <= now and row["id"] not in _running:
                interval = max(5, int(row.get("interval_minutes") or 60))
                db.upsert("crawl_schedules", {
                    "id": row["id"], "next_run_at": now + timedelta(minutes=interval),
                })
                due.append(row)
        return due

    due = await asyncio.get_running_loop().run_in_executor(None, _due)
    for doc in due:
        asyncio.create_task(_run_schedule(doc))


async def scheduler_loop() -> None:
    """lifespan 启动的后台调度循环；MySQL 不可用时静默跳过本轮。"""
    logger.info("schedule runner started (tick=%.0fs)", _TICK_SECONDS)
    while True:
        try:
            await _tick()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.debug(f"scheduler tick skipped: {e}")
        await asyncio.sleep(_TICK_SECONDS)

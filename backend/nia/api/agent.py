"""
自主爬取 Agent API — 启动 / SSE 实时事件流 / 取消 / 历史回放。

v3 事件总线设计（对比旧版纯内存环形缓冲）：
- 每个事件在内存缓冲之外**同步追加到 Redis Stream**（`nia:agent:{run_id}:events`，
  MAXLEN 裁剪 + 24h TTL）。Redis 不可用时静默降级为纯内存模式（旧行为）。
- SSE 帧带 `id: <seq>`；浏览器 EventSource 断线重连自动携带 Last-Event-ID 头，
  服务端从 seq+1 续传 —— 内存路径与 Redis 路径同一套序号语义。
- run 被内存 GC 或后端重启后，SSE 与 `GET /{run_id}/events` 回放端点直接读
  Redis Stream 补齐历史 —— 任务状态不再"重启即失忆"。
- 没有消费方时也不会阻塞后台任务（事件先落缓冲，消费方按 seq 增量拉取）。
"""

import asyncio
import json
import logging
import time
import uuid
from dataclasses import dataclass, field

from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, field_validator

from nia.agent.agent import AutonomousCrawlAgent
from nia.agent.events import AgentEvent, AgentEventType
from nia.agent.state import AgentState
from nia.crawler.models import CrawlConfig
from nia.utils.config import Config
from nia.utils.timeutil import utcnow
from nia.utils.url_safety import is_safe_url
from nia.api.prerequisites import require_llm_configured
from nia.api.projects import resolve_project_id, require_project
from nia.services import slots, task_registry

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/agent", tags=["agent"])

_MAX_RUNS_IN_MEMORY = 50
_MAX_EVENTS_BUFFERED = 2000
_STREAM_WALL_LIMIT = 3600.0
_STREAM_TTL = 24 * 3600
_STREAM_MAXLEN = 5000


@dataclass
class AgentRun:
    state: AgentState
    config: CrawlConfig
    events: list[AgentEvent] = field(default_factory=list)
    dropped: int = 0
    seq: int = 0  # 全局事件序号（内存与 Redis Stream 共用一套编号）
    finished: bool = False
    notify: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task | None = None
    registered_status: bool = False


_runs: dict[str, AgentRun] = {}


# ── Redis Stream 事件总线（尽力而为，失败降级纯内存） ────────────


class _EventBus:
    def __init__(self):
        self._redis = None
        self._disabled = False
        self._version_checked = False

    async def _get_redis(self):
        if self._disabled:
            return None
        if self._redis is None:
            try:
                import redis.asyncio as aioredis

                self._redis = aioredis.from_url(Config.REDIS_URL, decode_responses=True, protocol=2)
                await self._redis.ping()
            except Exception as e:
                logger.warning(f"agent event bus: Redis 不可用，降级纯内存模式（{e}）")
                self._disabled = True
                return None
        if not self._version_checked:
            self._version_checked = True
            # Redis Stream 需要 5.0+（Windows 老版 3.0.504 没有 XADD/XRANGE）。
            # 不支持时显式警告并降级 —— 回放/重启恢复仅限 run 存活于内存期间。
            try:
                version = (await self._redis.info("server")).get("redis_version", "0")
                major = int(version.split(".")[0] or 0)
                if major < 5:
                    logger.warning(
                        f"agent event bus: Redis {version} 不支持 Stream（需要 5.0+），"
                        "事件持久化/重启恢复已降级为纯内存模式。请升级 Redis 后自动恢复。"
                    )
                    self._disabled = True
                    return None
            except Exception as e:
                logger.debug(f"redis version check failed: {e}")
        return self._redis

    @staticmethod
    def _key(run_id: str) -> str:
        return f"nia:agent:{run_id}:events"

    async def publish(self, run_id: str, ev: AgentEvent) -> None:
        client = await self._get_redis()
        if client is None:
            return
        try:
            payload = json.dumps(ev.to_payload(), ensure_ascii=False)
            await client.xadd(
                self._key(run_id),
                {"type": ev.type.value, "payload": payload},
                id=f"{ev.seq}-0",  # 与内存 seq 对齐，Last-Event-ID 续读语义一致
                maxlen=_STREAM_MAXLEN,
                approximate=True,
            )
            if ev.seq == 1:  # 首事件时设置整条流的过期
                await client.expire(self._key(run_id), _STREAM_TTL)
        except Exception as e:
            logger.debug(f"event bus publish failed: {e}")

    async def read_since(self, run_id: str, after_seq: int, count: int = 200) -> list[dict]:
        """读取 seq > after_seq 的事件（按 payload 内 seq 过滤，容忍 Redis id 漂移）。"""
        client = await self._get_redis()
        if client is None:
            return []
        try:
            start = f"({max(0, after_seq)}-0" if after_seq > 0 else "-"
            entries = await client.xrange(self._key(run_id), min=start, max="+", count=count * 2)
            out: list[dict] = []
            for _entry_id, fields in entries:
                try:
                    payload = json.loads(fields.get("payload", "{}"))
                except (json.JSONDecodeError, AttributeError):
                    continue
                if isinstance(payload, dict) and payload.get("seq", 0) > after_seq:
                    out.append(payload)
            out.sort(key=lambda p: p.get("seq", 0))
            return out[:count]
        except Exception as e:
            logger.debug(f"event bus read failed: {e}")
            return []

    async def finished_marker(self, run_id: str) -> bool:
        """run 是否已终结（流里存在 finish/error/_eof）。"""
        client = await self._get_redis()
        if client is None:
            return False
        try:
            entries = await client.xrange(self._key(run_id), min="-", max="+", count=_STREAM_MAXLEN)
            for _eid, fields in entries:
                if fields.get("type") in ("finish", "error", AgentEventType.EOF.value):
                    return True
            return False
        except Exception:
            return False


_bus = _EventBus()

# publish 任务引用集：asyncio.create_task 的返回值若无人引用可能被 GC 中途回收
_pending_publishes: set[asyncio.Task] = set()


def _emit(run: AgentRun, ev: AgentEvent) -> None:
    """分配序号 → 追加内存缓冲 → 唤醒消费方 → 异步落 Redis Stream。"""
    run.seq += 1
    ev.seq = run.seq
    run.events.append(ev)
    overflow = len(run.events) - _MAX_EVENTS_BUFFERED
    if overflow > 0:
        del run.events[:overflow]
        run.dropped += overflow
    run.notify.set()
    if ev.type is not AgentEventType.EOF:
        task = asyncio.create_task(_bus.publish(run.state.run_id, ev))
        _pending_publishes.add(task)
        task.add_done_callback(_pending_publishes.discard)


# ── 请求模型 ─────────────────────────────────────────────────────


class AgentRequest(BaseModel):
    goal: str
    seeds: list[str]
    max_pages: int | None = Field(default=None, ge=1, le=200)
    max_depth: int | None = Field(default=None, ge=0, le=5)
    use_js: bool = False
    retry_of: str | None = Field(default=None, max_length=64)  # 由任务中心重试创建时记录原任务
    project_id: str | None = Field(default=None, max_length=64)

    @field_validator("goal")
    @classmethod
    def _goal(cls, v: str) -> str:
        v = (v or "").strip()
        if not v:
            raise ValueError("目标不能为空")
        if len(v) > 2000:
            raise ValueError("目标过长，最多 2000 字符")
        return v

    @field_validator("seeds")
    @classmethod
    def _seeds(cls, v: list[str]) -> list[str]:
        cleaned = []
        for s in v or []:
            s = (s or "").strip()
            if not s:
                continue
            # resolve=True：连 DNS 解析结果一起校验，防「域名指向内网」的种子
            # （localtest.me / nip.io 类）借 JS 渲染路径探测内网
            ok, reason = is_safe_url(s, resolve=True)
            if not ok:
                raise ValueError(f"种子 URL 不合法（{reason}）: {s}")
            if s not in cleaned:  # 重复种子去重，避免浪费页面预算
                cleaned.append(s)
        if not cleaned:
            raise ValueError("至少需要一个有效的种子 URL")
        if len(cleaned) > 10:
            raise ValueError("种子 URL 最多 10 个")
        return cleaned


# ── 后台运行 + 持久化 ────────────────────────────────────────────


def _persist_run(state: AgentState, finished: bool = False) -> None:
    """把 agent run 记录落 MySQL；失败不影响实时运行。

    启动时先落一条 running 记录（刷新/重启后任务不会凭空消失），
    结束时写终态与 finished_at；报告、发现与 usage 长期保留在 MySQL。
    """
    try:
        from nia.storage.database import get_db

        doc = state.to_dict()
        if finished:
            doc["finished_at"] = utcnow().isoformat()
        get_db().upsert("agent_runs", doc)
    except Exception as e:
        logger.warning(f"persist agent run failed: {e}")


async def _runner(run_id: str) -> None:
    run = _runs[run_id]

    # v3.2：Agent 抓到的页面落库 + RAG 索引（打通「Agent 采集 → 语义问答」闭环）。
    # 保存原始 HTML，供数据详情预览；持久化失败通过事件和最终状态反馈。
    from nia.api.crawl import _persist_page

    async def on_page(page) -> None:
        result = await asyncio.get_running_loop().run_in_executor(
            None,
            _persist_page,
            page.url,
            page.title,
            page.text,
            page.html,
            run.state.run_id,
            "agent",
            "",
            run.state.project_id or "default",
        )
        if not result.stored:
            run.state.storage_errors += 1
        elif not result.indexed and not result.index_pending:
            run.state.index_errors += 1
        if result.error:
            _emit(run, AgentEvent("observation", {
                "tool": "persist_page",
                "result": {"url": page.url, "stored": result.stored, "indexed": result.indexed, "warning": result.error},
            }))

    try:
        agent = AutonomousCrawlAgent(run.state, run.config, on_page=on_page)
        async for ev in agent.run():
            _emit(run, ev)
    except asyncio.CancelledError:
        run.state.status = "cancelled"
        _emit(run, AgentEvent("error", {"message": "任务已被取消"}))
        raise
    except Exception as e:
        logger.exception("agent runner crashed")
        run.state.status = "error"
        run.state.error = str(e)[:300]
        _emit(run, AgentEvent("error", {"message": str(e)[:300]}))
    finally:
        run.finished = True
        try:
            await asyncio.get_running_loop().run_in_executor(None, _persist_run, run.state, True)
        except Exception as e:
            logger.warning(f"persist agent run failed: {e}")
        _emit(run, AgentEvent(AgentEventType.EOF, {}))
        if not run.registered_status:
            task_registry.update_status(run.state.run_id, run.state.status or "failed", run.state.error or "")
            slots.release()
            run.registered_status = True


def _gc_runs() -> None:
    """限制内存中保留的 run 数量。"""
    if len(_runs) <= _MAX_RUNS_IN_MEMORY:
        return
    done = [rid for rid, r in _runs.items() if r.finished or (r.task and r.task.done())]
    for rid in done[: len(_runs) - _MAX_RUNS_IN_MEMORY]:
        r = _runs.pop(rid, None)
        if r is not None and r.task is not None and not r.task.done():
            r.task.cancel()


def _active_runs(project_id: str | None = None) -> int:
    runs = list(_runs.values())
    if project_id:
        runs = [r for r in runs if (getattr(r.state, "project_id", None) or "default") == project_id]
    return sum(1 for r in runs if not r.finished)


def _sse_frame(payload: dict) -> str:
    data = json.dumps(payload, ensure_ascii=False)
    seq = payload.get("seq", 0)
    return f"id: {seq}\ndata: {data}\n\n"


# ── 端点 ─────────────────────────────────────────────────────────


@router.post("")
async def start_agent(req: AgentRequest, request: Request = None):
    """启动一个自主爬取 Agent，立即返回 run_id（支持 Idempotency-Key 防重复）。"""
    require_llm_configured()
    project_id = require_project(resolve_project_id(request, req.project_id))
    req.project_id = project_id
    idem_key = request.headers.get("idempotency-key") if request is not None else None
    existing = task_registry.lookup("agent", idem_key)
    if existing:
        return task_registry._response_of(existing)
    if not slots.try_acquire():
        raise HTTPException(429, f"同时运行的任务已达上限（{Config.MAX_CONCURRENT_CRAWLS}），请稍后再试")

    run_id = uuid.uuid4().hex
    state = AgentState(run_id=run_id, goal=req.goal, seeds=req.seeds, project_id=project_id)
    if req.max_pages is not None:
        state.budget_pages = req.max_pages
    config = CrawlConfig(
        max_depth=req.max_depth if req.max_depth is not None else Config.CRAWL_MAX_DEPTH,
        max_pages=state.budget_pages,
        use_js=req.use_js,
    )
    state.task_config = {
        "goal": req.goal,
        "seeds": list(req.seeds),
        "max_pages": state.budget_pages,
        "max_depth": config.max_depth,
        "use_js": req.use_js,
        "retry_of": req.retry_of,
        "project_id": project_id,
    }
    run = AgentRun(state=state, config=config)
    _runs[run_id] = run
    response = {"run_id": run_id, "status": "running", "goal": req.goal, "seeds": req.seeds, "project_id": project_id}
    dup = task_registry.register(run_id, "agent", project_id, idem_key, response, status="running")
    if dup:
        _runs.pop(run_id, None)
        slots.release()
        return dup
    # 先落初始快照：刷新/重启后任务详情仍能找到它（无运行实例时显示为已中断）
    try:
        await asyncio.get_running_loop().run_in_executor(None, _persist_run, state, False)
    except Exception as e:
        logger.warning(f"persist initial agent run failed: {e}")
    run.task = asyncio.create_task(_runner(run_id))
    _gc_runs()
    return response


@router.get("/{run_id}/stream")
async def stream_agent(
    run_id: str,
    after: int = Query(0, ge=0),
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
):
    """SSE：实时推送 Agent 的思考/动作/观察/发现/报告。

    支持断线重连：浏览器自动携带 Last-Event-ID，从该 seq 之后续传；
    任务详情页恢复时也可用 `?after=<seq>` 从已回放的位置续接。
    run 已被 GC/重启时从 Redis Stream 恢复。
    """
    after_seq = max(0, int(after or 0))
    if last_event_id and last_event_id.isdigit():
        after_seq = max(after_seq, int(last_event_id))

    run = _runs.get(run_id)
    if run is not None:
        return StreamingResponse(
            _stream_from_memory(run, after_seq),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
        )

    # run 不在内存（GC/重启）：从 Redis Stream 恢复
    if not await _bus.finished_marker(run_id) and after_seq == 0 and not await _bus.read_since(run_id, 0, count=1):
        raise HTTPException(404, "任务不存在或已过期")
    return StreamingResponse(
        _stream_from_bus(run_id, after_seq),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
    )


async def _stream_from_memory(run: AgentRun, after_seq: int):
    # 以绝对序号续传，缓冲裁剪后不能再把列表下标当作全局序号。
    cursor = after_seq
    deadline = time.monotonic() + _STREAM_WALL_LIMIT
    while True:
        for ev in list(run.events):
            if ev.seq <= cursor:
                continue
            cursor = ev.seq
            if ev.type is AgentEventType.EOF:
                yield "data: [DONE]\n\n"
                return
            yield ev.to_sse()
        if run.finished:
            yield "data: [DONE]\n\n"
            return
        if time.monotonic() > deadline:
            yield "event: timeout\ndata: [DONE]\n\n"
            return
        run.notify.clear()
        try:
            await asyncio.wait_for(run.notify.wait(), timeout=15.0)
        except asyncio.TimeoutError:
            yield ": heartbeat\n\n"


async def _stream_from_bus(run_id: str, after_seq: int):
    """从 Redis Stream 续传/回放（run 已不在内存时）。"""
    deadline = time.monotonic() + _STREAM_WALL_LIMIT
    idle_seconds = 0.0
    while True:
        payloads = await _bus.read_since(run_id, after_seq)
        for payload in payloads:
            after_seq = max(after_seq, payload.get("seq", 0))
            if payload.get("type") in ("finish", "error", AgentEventType.EOF.value):
                yield _sse_frame(payload)
                yield "data: [DONE]\n\n"
                return
            yield _sse_frame(payload)
        if time.monotonic() > deadline:
            yield "event: timeout\ndata: [DONE]\n\n"
            return
        await asyncio.sleep(1.0)
        idle_seconds += 1.0
        if idle_seconds >= 15.0:  # 与内存路径一致的心跳，防代理掐断空闲连接
            idle_seconds = 0.0
            yield ": heartbeat\n\n"


def _load_run_doc(run_id: str) -> dict | None:
    """读取持久化的运行快照（报告与发现长期保留；事件只保留 24 小时）。"""
    try:
        from nia.storage.database import get_db

        return get_db().get("agent_runs", run_id=run_id)
    except Exception as e:
        logger.warning(f"read agent run failed: {e}")
        return None


@router.get("/{run_id}/events")
async def replay_agent_events(
    run_id: str,
    after: int = Query(0, ge=0),
    limit: int = Query(500, ge=1, le=2000),
):
    """历史回放（分页）：内存优先，回退 Redis Stream，事件过期时回退已保存快照。

    响应带 next_after / has_more / events_expired / snapshot，前端据此分页拉全，
    事件过期（默认 24h）后仍能恢复报告与摘要，而不是停在"运行中"。
    """
    run = _runs.get(run_id)
    if run is not None:
        available = [ev.to_payload() for ev in run.events if ev.seq > after and ev.type is not AgentEventType.EOF]
        page = available[:limit]
        first_seq = next((ev.seq for ev in run.events if ev.type is not AgentEventType.EOF), None)
        trimmed = bool(run.dropped or (first_seq is not None and first_seq > 1 and after < first_seq - 1))
        return {
            "run_id": run_id,
            "finished": run.finished,
            "status": run.state.status,
            "events": page,
            "next_after": int(page[-1]["seq"]) if page else after,
            "has_more": len(available) > limit,
            "events_available": True,
            "events_expired": False,
            "incomplete": trimmed,
            "message": "部分早期事件已被缓冲裁剪，结果与报告仍完整" if trimmed else "",
            "snapshot": None,
        }

    # 不在内存：读 Redis Stream（断线续传/回放）
    payloads = [
        p for p in await _bus.read_since(run_id, after, count=limit + 1)
        if p.get("type") != AgentEventType.EOF.value
    ]
    has_stream = bool(await _bus.read_since(run_id, 0, count=1))
    if has_stream:
        page = payloads[:limit]
        return {
            "run_id": run_id,
            "finished": await _bus.finished_marker(run_id),
            "status": None,
            "events": page,
            "next_after": int(page[-1]["seq"]) if page else after,
            "has_more": len(payloads) > limit,
            "events_available": True,
            "events_expired": False,
            "incomplete": False,
            "message": "",
            "snapshot": None,
        }

    # 事件不可用（超过 24h TTL 或后端重启后 Redis 未保留）：回退 MySQL 快照
    doc = await asyncio.get_running_loop().run_in_executor(None, _load_run_doc, run_id)
    if not doc:
        raise HTTPException(404, "任务不存在，或事件与运行记录均已过期")
    raw_status = doc.get("status") or ""
    # 数据库有记录但本进程没有运行实例：原始 running/queued 已无法继续，按中断处理
    effective = "interrupted" if raw_status in ("", "running", "queued") else raw_status
    terminal = effective not in ("running", "queued")
    snapshot = {
        "status": effective,
        "goal": doc.get("goal") or "",
        "report": doc.get("report") or "",
        "findings": doc.get("findings") or [],
        "error": doc.get("error") or "",
        "pages_used": doc.get("pages_used") or 0,
        "steps_used": doc.get("steps_used") or 0,
        "finding_count": doc.get("finding_count", len(doc.get("findings") or [])),
        "usage": doc.get("usage") or {},
    }
    return {
        "run_id": run_id,
        "finished": True,
        "status": effective,
        "events": [],
        "next_after": after,
        "has_more": False,
        "events_available": False,
        "events_expired": True,
        "incomplete": True,
        "message": (
            "事件回放已过期（事件仅保留 24 小时），已恢复保存的报告与摘要"
            if terminal
            else "后端已重启，该任务的运行实例已中断；事件回放不可用，可重试任务"
        ),
        "snapshot": snapshot,
    }


@router.post("/{run_id}/cancel")
async def cancel_agent(run_id: str):
    run = _runs.get(run_id)
    if run is None:
        raise HTTPException(404, "任务不存在")
    run.state.cancel()
    return {"message": "已请求取消，Agent 将尽快收尾汇总"}


@router.get("/{run_id}")
async def get_agent_run(run_id: str):
    run = _runs.get(run_id)
    if run is not None:
        data = run.state.to_dict()
        data["finished"] = run.finished
        return data
    # 回退 MySQL
    try:
        from nia.storage.database import get_db

        doc = get_db().get("agent_runs", run_id=run_id)
        if doc:
            return doc
    except Exception as e:
        logger.warning(f"read agent run failed: {e}")
    raise HTTPException(404, "任务不存在")


@router.get("")
async def list_agent_runs(request: Request, limit: int = Query(20, ge=1, le=100)):
    """最近的 Agent 运行记录（按当前项目隔离，与其它数据视图口径一致）。"""
    project_id = resolve_project_id(request)
    require_project(project_id)
    try:
        from nia.storage.database import get_db

        return {"runs": get_db().list(
            "agent_runs", filters={"project_id": project_id},
            order_by="created_at", limit=limit, exclude=("report", "findings"),
        )}
    except Exception as e:
        logger.warning(f"list agent runs failed: {e}")
        raise HTTPException(503, "无法读取历史运行，请检查 MySQL 连接后重试") from e

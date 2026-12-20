"""
爬取 API — 异步后台任务 + SSE 实时进度 + MySQL 存储

注意：进度事件保存在进程内的环形缓冲中，SSE 端以 0.3s 轮询读取。
旧实现把同步 redis pubsub.get_message(timeout=1.0) 直接放进 async generator，
每个 SSE 连接都会阻塞事件循环最多 1 秒；而且 _publish_progress 每次进度
都新建一个 Redis 连接（不关闭），把内存状态更新放在 publish 之后同一个
try 里 —— Redis 一挂，任务进度就永远停在 0。
"""

import asyncio
import json
import logging
import threading
import time
import uuid
from typing import AsyncGenerator
from urllib.parse import urljoin, urlparse

import httpx
from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from nia.utils.config import Config
from nia.utils.timeutil import utcnow
from nia.utils.url_safety import is_safe_url
from nia.api.prerequisites import require_llm_configured
from nia.api.projects import resolve_project_id, require_project
from nia.crawler.models import PagePersistenceResult
from nia.services import slots, task_registry

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/crawl", tags=["crawl"])

# ── 内存任务状态（轻量级，适合单实例） ──────────────────────────
_tasks: dict[str, dict] = {}
_batches: dict[str, dict] = {}
_MAX_TASKS_IN_MEMORY = 200
_MAX_HISTORY = 500
_STREAM_WALL_LIMIT = 900.0


def _validate_url(url: str) -> str:
    """校验 URL 安全性，防止 SSRF。返回清理后的 URL。"""
    url = (url or "").strip()
    if not url:
        raise HTTPException(400, "URL 不能为空")
    ok, reason = is_safe_url(url, resolve=True)
    if not ok:
        raise HTTPException(400, reason)
    return url


# ── 数据模型 ─────────────────────────────────────────────────────


class CrawlRequest(BaseModel):
    url: str
    instruction: str = Field(min_length=1, max_length=2000)
    use_js: bool = False
    retry_of: str | None = Field(default=None, max_length=64)  # 任务中心重试创建时记录原任务
    project_id: str | None = Field(default=None, max_length=64)

    @field_validator("url")
    @classmethod
    def validate_url(cls, v: str) -> str:
        return _validate_url(v)

    @field_validator("instruction")
    @classmethod
    def validate_instruction(cls, v: str) -> str:
        v = (v or "").strip()
        if not v:
            raise ValueError("提取指令不能为空")
        return v


# ── MySQL 存储 ────────────────────────────────────────────────────


def _get_db():
    from nia.storage.database import get_db

    return get_db()


def _persist_task_row(task: dict) -> None:
    """把任务状态写入 MySQL（隐藏内存专用的 history / events 字段）。"""
    try:
        doc = {k: v for k, v in task.items() if k not in ("history", "events")}
        _get_db().upsert("crawl_tasks", doc)
    except Exception as e:
        logger.warning(f"Failed to save task to MySQL: {e}")


def _save_task(task: dict) -> None:
    """保存任务状态到内存 + MySQL。"""
    _tasks[task["task_id"]] = task
    _gc_tasks()
    _persist_task_row(task)


def _load_task_from_db(task_id: str) -> dict | None:
    try:
        return _get_db().get("crawl_tasks", task_id=task_id)
    except Exception as e:
        logger.warning(f"Failed to read task from MySQL: {e}")
        return None


# ── 进度广播（内存环形缓冲 + 尽力而为的 Redis 发布） ──────────────

_redis_client = None
_redis_lock = threading.Lock()
# 主事件循环引用：线程池里的任务需要把浏览器渲染协程投递回来执行
_main_loop: asyncio.AbstractEventLoop | None = None


def _publish_redis(payload: str) -> None:
    """尽力而为地把进度发到 Redis（多进程/外部订阅用）；失败只记日志。"""
    global _redis_client
    try:
        import redis as redis_lib

        with _redis_lock:
            if _redis_client is None:
                _redis_client = redis_lib.from_url(Config.REDIS_URL, decode_responses=True, protocol=2)
        _redis_client.publish("nia:crawl:progress", payload)
    except Exception as e:
        logger.debug(f"Redis publish skipped: {e}")


def _publish_progress(task_id: str, step: str, progress: int, message: str, status: str | None = None) -> None:
    """更新内存任务状态并追加一条历史事件。先更新内存，再发 Redis。"""
    task = _tasks.get(task_id)
    entry = {"step": step, "progress": progress, "message": message}
    if task is not None:
        task["step"] = step
        task["progress"] = progress
        task["message"] = message
        if status:
            task["status"] = status
        history = task.setdefault("history", [])
        history.append(entry)
        if len(history) > _MAX_HISTORY:
            del history[: len(history) - _MAX_HISTORY]
    _publish_redis(json.dumps({"task_id": task_id, **entry}, ensure_ascii=False))


def _gc_tasks() -> None:
    if len(_tasks) <= _MAX_TASKS_IN_MEMORY:
        return
    finished = [tid for tid, t in _tasks.items() if t.get("status") in ("completed", "partial", "failed", "cancelled")]
    for tid in finished[: len(_tasks) - _MAX_TASKS_IN_MEMORY]:
        _tasks.pop(tid, None)


def _active_tasks(project_id: str | None = None) -> int:
    items = list(_tasks.values()) + list(_batches.values())
    if project_id:
        items = [t for t in items if (t.get("project_id") or "default") == project_id]
    return sum(1 for t in items
               if t.get("status") not in ("completed", "partial", "failed", "cancelled"))


# ── 爬取核心逻辑 ─────────────────────────────────────────────────


def _sync_fetch(url: str, use_js: bool) -> str:
    """同步抓取（在线程池中运行）。非 JS 路径也要做 SSRF 校验与体积上限。"""
    ok, reason = is_safe_url(url, resolve=True)
    if not ok:
        raise ValueError(f"URL 不合法：{reason}")
    if use_js:
        # 浏览器池绑定在 FastAPI 主事件循环上（Playwright 不能跨事件循环复用），
        # 所以这里把协程投递回主循环执行，而不是在本线程里新建事件循环。
        if _main_loop is None or _main_loop.is_closed():
            raise RuntimeError("JS 渲染不可用：主事件循环未就绪")
        from nia.crawler.browser_pool import AsyncBrowserPool

        future = asyncio.run_coroutine_threadsafe(
            AsyncBrowserPool.fetch(url, timeout=max(30.0, Config.CRAWL_REQUEST_TIMEOUT * 2.0)),
            _main_loop,
        )
        data = future.result(timeout=max(60.0, Config.CRAWL_REQUEST_TIMEOUT * 2.0 + 30.0))
        if not data.get("success"):
            raise RuntimeError(f"JS 渲染失败: {data.get('error') or 'unknown'}")
        return data.get("html", "") or ""

    max_bytes = Config.CRAWL_MAX_CONTENT_BYTES
    client_kwargs: dict = {
        "timeout": httpx.Timeout(Config.CRAWL_REQUEST_TIMEOUT, connect=10.0),
        "follow_redirects": False,
        "trust_env": False,
        "headers": {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"},
    }
    if Config.CRAWL_PROXY_URL:
        client_kwargs["proxy"] = Config.CRAWL_PROXY_URL
    with httpx.Client(**client_kwargs) as client:
        current = url
        for _ in range(5):
            # 流式读取：先看 Content-Length，再按上限截断，避免大文件/解压炸弹整页进内存
            with client.stream("GET", current) as resp:
                if resp.status_code in (301, 302, 303, 307, 308):
                    location = resp.headers.get("location")
                    if not location:
                        raise RuntimeError(f"重定向缺少 Location (HTTP {resp.status_code})")
                    current = urljoin(current, location)
                    ok, reason = is_safe_url(current, resolve=True)
                    if not ok:
                        raise ValueError(f"重定向目标不合法：{reason}")
                    continue
                resp.raise_for_status()
                declared = resp.headers.get("content-length")
                if declared and declared.isdigit() and int(declared) > max_bytes:
                    raise RuntimeError(f"响应体过大: {declared} 字节（上限 {max_bytes}）")
                buf = bytearray()
                truncated = False
                for chunk in resp.iter_bytes():
                    if not chunk:
                        continue
                    remaining = max_bytes - len(buf)
                    if remaining <= 0:
                        truncated = True
                        break
                    if len(chunk) > remaining:
                        buf.extend(chunk[:remaining])
                        truncated = True
                        break
                    buf.extend(chunk)
                if truncated:
                    logger.info("响应体超过上限已截断: %s (%d 字节)", current, max_bytes)
                encoding = resp.encoding or "utf-8"
                try:
                    return bytes(buf).decode(encoding, errors="replace")
                except (LookupError, UnicodeDecodeError):
                    return bytes(buf).decode("utf-8", errors="replace")
        raise RuntimeError("重定向次数过多")


def _check_cancel(task_id: str) -> None:
    if (_tasks.get(task_id) or {}).get("cancel_requested"):
        raise CrawlCancelled("任务已被取消")


def _do_crawl(task_id: str, url: str, instruction: str, use_js: bool, project_id: str = "default") -> None:
    """同步执行爬取任务（在线程池中运行，不阻塞事件循环）。"""
    existing = _tasks.get(task_id) or {}
    result = {
        "task_id": task_id,
        "kind": "single",
        "url": url,
        "instruction": instruction,
        "use_js": use_js,
        "project_id": project_id,
        "retry_of": existing.get("retry_of"),
        "status": "running",
        "progress": 0,
        "step": "fetch",
        "message": "",
        "history": existing.get("history") or [],
        "created_at": existing.get("created_at") or utcnow().isoformat(),
    }
    _save_task(result)

    data_id = ""
    data_stored = False
    try:
        # Step 1: 抓取页面
        _publish_progress(task_id, "fetch", 10, "正在抓取页面...")
        html_content = _sync_fetch(url, use_js)
        if not html_content:
            raise RuntimeError("Empty page content")
        _publish_progress(task_id, "fetch", 25, f"抓取完成，{len(html_content)} 字节")
        _check_cancel(task_id)

        # Step 2: 解析 HTML
        _publish_progress(task_id, "parse", 30, "正在解析页面结构...")
        from lxml import html as lxml_html

        tree = lxml_html.fromstring(html_content)
        title = ""
        title_el = tree.cssselect("title")
        if title_el:
            title = title_el[0].text_content().strip()

        for tag in tree.cssselect("script, style, noscript"):
            parent = tag.getparent()
            if parent is not None:
                parent.remove(tag)
        text_content = tree.text_content()
        lines = [line.strip() for line in text_content.splitlines() if line.strip()]
        text_content = "\n".join(lines)
        if len(text_content) > 10000:
            text_content = text_content[:10000]
        _publish_progress(task_id, "parse", 40, f"解析完成，标题: {title or '(无)'}")
        _check_cancel(task_id)

        # Step 3: AI 提取
        extracted_data: dict = {}
        extraction_method = "none"
        if instruction:
            _publish_progress(task_id, "ai", 50, "AI 正在提取数据...")
            try:
                from nia.ai.llm_client import LLMClient, loads_json_loose

                llm = LLMClient()
                try:
                    messages = [
                        {"role": "system", "content": (
                            "You are a web data extraction assistant. "
                            "Extract data from the HTML according to the instruction. "
                            "Return ONLY valid JSON with the extracted fields."
                        )},
                        {"role": "user", "content": (
                            f"Instruction: {instruction}\n\n"
                            f"<<<PAGE_HTML_START>>>\n{html_content[:8000]}\n<<<PAGE_HTML_END>>>"
                        )},
                    ]
                    _publish_progress(task_id, "ai", 60, "调用 LLM 中...")
                    response = llm.chat(messages, temperature=0.1)
                    _publish_progress(task_id, "ai", 75, "解析提取结果...")
                    extracted_data = loads_json_loose(response) or {}
                    # 空结果不算成功，避免把"没提取到"当成"已提取"
                    extraction_method = "ai" if extracted_data else "failed"
                    _publish_progress(task_id, "ai", 80, f"提取完成，{len(extracted_data)} 个字段")
                finally:
                    llm.close()
            except Exception as e:
                logger.error(f"AI extraction failed: {e}")
                _publish_progress(task_id, "ai", 80, f"AI 提取失败: {str(e)[:100]}")
                extraction_method = "failed"

        _check_cancel(task_id)
        # Step 4: 存入 MySQL
        _publish_progress(task_id, "store", 85, "保存到数据库...")
        data_id = str(uuid.uuid4())
        domain = urlparse(url).netloc
        new_hash = _content_hash(text_content)
        changed_from = _detect_change(url, text_content, new_hash, project_id, task_id)
        try:
            _get_db().insert("crawled_data", {
                "id": data_id,
                "url": url,
                "domain": domain,
                "title": title,
                "content": text_content,
                "raw_html": html_content,
                "extracted_data": extracted_data,
                "extraction_method": extraction_method,
                "dom_hash": new_hash,
                "metadata": {"task_id": task_id, **({"changed_from": changed_from} if changed_from else {})},
                "project_id": project_id,
                "index_status": "pending",
                "created_at": utcnow(),
            })
            data_stored = True
        except Exception as e:
            logger.error(f"MySQL insert failed: {e}")

        # Step 5: RAG 索引（异步队列或同步回退；只有真的存进库才索引）
        if data_stored:
            _publish_progress(task_id, "index", 90, "建立检索索引...")
            try:
                if Config.INDEX_ASYNC:
                    from nia.services.indexing import get_index_service

                    get_index_service().enqueue(data_id)
                    _publish_progress(task_id, "index", 92, "已加入异步索引队列")
                else:
                    from nia.rag.rag_engine import get_rag_engine

                    get_rag_engine().index_data(
                        url=url, title=title, content=text_content, crawled_data_id=data_id,
                        project_id=project_id,
                    )
                    _get_db().upsert("crawled_data", {"id": data_id, "index_status": "indexed", "indexed_at": utcnow()})
            except Exception as e:
                logger.warning(f"RAG indexing failed: {e}")
                _publish_progress(task_id, "index", 92, f"语义索引跳过: {str(e)[:100]}")

        _publish_progress(task_id, "done", 100, "爬取完成！", status="completed")
        result.update({
            "status": "completed",
            "title": title,
            "domain": domain,
            "extracted_data": extracted_data,
            "extraction_method": extraction_method,
            "data_id": data_id if data_stored else "",
            "progress": 100,
            "step": "done",
            "message": "爬取完成！",
            "finished_at": utcnow().isoformat(),
        })

    except CrawlCancelled as e:
        logger.info(f"Crawl {task_id} cancelled: {e}")
        result.update({
            "status": "cancelled",
            "error": "",
            "progress": 80,
            "step": "cancelled",
            "message": "任务已取消",
            "finished_at": utcnow().isoformat(),
        })
        _publish_progress(task_id, "cancelled", 80, "任务已取消", status="cancelled")
    except Exception as e:
        logger.error(f"Crawl failed: {e}")
        result.update({
            "status": "failed",
            "error": str(e)[:500],
            "progress": 100,
            "step": "error",
            "message": str(e)[:200],
            "finished_at": utcnow().isoformat(),
        })
        _publish_progress(task_id, "error", 100, f"失败: {str(e)[:200]}", status="failed")

    _save_task(result)
    task_registry.update_status(task_id, result.get("status", "failed"), result.get("error", ""))


# 线程池 future 的强引用（否则可能被 GC 掉，且无法观测失败）
_crawl_futures: set = set()


def _crawl_done(fut) -> None:
    _crawl_futures.discard(fut)
    slots.release()
    exc = fut.exception()
    if exc is not None:
        logger.error(f"crawl task crashed: {exc}")


# ── API 端点 ─────────────────────────────────────────────────────


@router.get("/results")
async def get_crawl_results(
    request: Request,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    project_id: str | None = Query(None),
):
    """获取爬取结果列表（从 MySQL 分页查询）。

    注意：本路由必须注册在 `/{task_id}` 之前，否则 "/api/crawl/results"
    会被当成 task_id="results" 匹配掉，永远返回 404。
    """
    try:
        db = _get_db()
        pid = resolve_project_id(request, project_id)
        filters = {"status": ["completed", "failed"], "project_id": pid}
        total = db.count("crawl_tasks", filters=filters)
        results = db.list("crawl_tasks", filters=filters, order_by="created_at", limit=page_size, offset=(page - 1) * page_size, exclude=("history",))
        return {
            "results": results,
            "total": total,
            "page": page,
            "page_size": page_size,
        }
    except Exception as e:
        logger.warning(f"Failed to read results from MySQL: {e}")
        return {"results": [], "total": 0, "page": page, "page_size": page_size}


@router.post("")
async def create_crawl_task(req: CrawlRequest, request: Request = None):
    """提交爬取任务（异步后台执行，立即返回 task_id）"""
    project_id = require_project(resolve_project_id(request, req.project_id))
    req.project_id = project_id
    idem_key = request.headers.get("idempotency-key") if request is not None else None
    existing = task_registry.lookup("single", idem_key)
    if existing:
        return task_registry._response_of(existing)
    if not slots.try_acquire():
        raise HTTPException(429, f"同时运行的任务已达上限（{Config.MAX_CONCURRENT_CRAWLS}），请稍后再试")

    task_id = str(uuid.uuid4())
    task = {
        "task_id": task_id,
        "kind": "single",
        "url": req.url,
        "instruction": req.instruction,
        "use_js": req.use_js,
        "retry_of": req.retry_of,
        "project_id": project_id,
        "status": "queued",
        "progress": 0,
        "step": "",
        "message": "已排队",
        "history": [],
        "created_at": utcnow().isoformat(),
    }
    _tasks[task_id] = task
    cycle = asyncio.get_running_loop()
    global _main_loop
    _main_loop = cycle
    response = {"task_id": task_id, "status": "queued", "message": "任务已提交，正在后台执行", "project_id": project_id}
    dup = task_registry.register(task_id, "single", project_id, idem_key, response, status="running")
    if dup:
        _tasks.pop(task_id, None)
        slots.release()
        return dup
    # 先落库：刷新/重启后任务中心仍能看到它（无运行实例时标记为已中断）
    await cycle.run_in_executor(None, _persist_task_row, task)
    try:
        fut = cycle.run_in_executor(None, _do_crawl, task_id, req.url, req.instruction, req.use_js, project_id)
    except Exception:
        slots.release()
        raise
    _crawl_futures.add(fut)
    fut.add_done_callback(_crawl_done)
    _gc_tasks()
    return response


@router.get("/{task_id}/progress")
async def stream_progress(task_id: str):
    """SSE 实时推送爬取进度。"""
    if task_id not in _tasks and task_id in _batches:
        # 批量任务的事件流复用 /batch/{id}/stream
        return await stream_batch(task_id)

    db_doc: dict | None = None
    if task_id not in _tasks:
        db_doc = await asyncio.get_running_loop().run_in_executor(None, _load_task_from_db, task_id)
        if db_doc is None:
            raise HTTPException(404, "任务不存在")

    async def event_generator() -> AsyncGenerator[str, None]:
        deadline = time.monotonic() + _STREAM_WALL_LIMIT
        idx = 0
        while True:
            task = _tasks.get(task_id)
            if task is not None:
                history = task.get("history") or []
                while idx < len(history):
                    yield f"data: {json.dumps(history[idx], ensure_ascii=False)}\n\n"
                    idx += 1
                if task.get("status") in ("completed", "failed"):
                    yield "data: [DONE]\n\n"
                    return
            elif db_doc is not None:
                # 内存里没有该任务（后端重启过）：
                # 已结束的任务直接补发终态；进行中的任务状态已丢失，如实告知并结束，
                # 避免客户端空等 15 分钟超时。
                final = {"step": "done" if db_doc.get("status") == "completed" else "error",
                         "progress": 100, "message": ""}
                if db_doc.get("status") in ("completed", "failed"):
                    final["message"] = f"任务已结束（{db_doc.get('status')}，来自数据库）"
                else:
                    final["step"] = "error"
                    final["message"] = "后端已重启，该任务的进行中状态已丢失，请重新提交"
                yield f"data: {json.dumps(final, ensure_ascii=False)}\n\n"
                yield "data: [DONE]\n\n"
                return
            if time.monotonic() > deadline:
                yield "event: timeout\ndata: [DONE]\n\n"
                return
            await asyncio.sleep(0.3)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
    )


@router.delete("/{task_id}")
async def delete_task(task_id: str):
    """删除任务（同时清理其落库数据与向量索引）。

    数据清理按任务关联精确删除：单任务用 data_id，批量/新任务用
    metadata.task_id；仅在找不到任何关联数据时才按 URL 兜底（兼容旧数据），
    避免误删其它任务抓到的同 URL 页面。
    """
    _tasks.pop(task_id, None)
    _batches.pop(task_id, None)

    def _cleanup() -> dict:
        from sqlalchemy import func, select

        db = _get_db()
        doc = db.get("crawl_tasks", task_id=task_id) or {}
        table = db.table("crawled_data")
        data_ids: set[str] = set()
        if doc.get("data_id"):
            data_ids.add(doc["data_id"])
        # 新数据：metadata.task_id 关联（批量任务 / 单任务统一）
        marker = func.json_unquote(func.json_extract(table.c["metadata"], "$.task_id"))
        with db.engine.connect() as conn:
            rows = conn.execute(select(table.c.id).where(marker == task_id)).all()
        data_ids.update(r[0] for r in rows)

        deleted = db.delete("crawl_tasks", filters={"task_id": task_id})
        try:
            db.delete("task_queue", filters={"id": task_id})
        except Exception:
            pass
        if not data_ids and doc.get("url"):
            # 旧数据兜底：按 URL 关联
            with db.engine.connect() as conn:
                rows = conn.execute(select(table.c.id).where(table.c.url == doc["url"])).all()
            data_ids.update(r[0] for r in rows)

        for did in data_ids:
            db.delete("crawled_data", filters={"id": did})

        # 同步清理向量索引与 BM25（FAISS IDMap2 remove_ids / BM25 重建）
        if data_ids:
            try:
                from nia.rag.vector_store import get_vector_store

                store = get_vector_store()
                for did in data_ids:
                    store.delete_vectors(did)
            except Exception as e:
                logger.warning(f"vector cleanup skipped for {len(data_ids)} docs: {e}")
            try:
                from nia.rag.bm25 import get_bm25_index

                idx = get_bm25_index()
                for did in data_ids:
                    idx.remove(did)
            except Exception as e:
                logger.debug(f"bm25 cleanup skipped: {e}")

        if deleted == 0 and not doc and not data_ids:
            return {"found": False}
        return {"found": True, "deleted_data": len(data_ids)}

    try:
        res = await asyncio.get_running_loop().run_in_executor(None, _cleanup)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, f"删除失败: {e}")
    if not res.get("found"):
        raise HTTPException(404, "任务不存在")
    return {"message": "已删除", "deleted_data": res.get("deleted_data", 0)}


# ── 并发批量 / 整站爬取（CrawlEngine） ──────────────────────────────


class BatchCrawlRequest(BaseModel):
    # 外部协议仍用 "schema"（alias），内部改名为 field_schema 以避开
    # BaseModel.schema() 冲突导致的 Pydantic 启动警告。
    model_config = ConfigDict(populate_by_name=True)
    seeds: list[str]
    instruction: str = Field("", max_length=2000)
    use_js: bool = False
    max_depth: int = Field(0, ge=0, le=5)      # 0 = 仅抓给定 URL；>0 = 整站跟随链接
    max_pages: int = Field(20, ge=1, le=500)
    same_domain_only: bool = True
    retry_of: str | None = Field(default=None, max_length=64)  # 任务中心重试创建时记录原任务
    project_id: str | None = Field(default=None, max_length=64)
    # 结构化字段 Schema：[{name,type,required,description,example}]
    field_schema: list[dict] = Field(default_factory=list, alias="schema")

    @field_validator("seeds")
    @classmethod
    def validate_seeds(cls, v: list[str]) -> list[str]:
        cleaned = [_validate_url(s) for s in (v or []) if s and s.strip()]
        if not cleaned:
            raise ValueError("至少需要一个有效的 URL")
        if len(cleaned) > 20:
            raise ValueError("URL 最多 20 个")
        return cleaned


def _content_hash(content: str) -> str:
    import hashlib

    return hashlib.sha1((content or "").encode("utf-8", "ignore")).hexdigest()


def _detect_change(
    page_url: str, content: str, new_hash: str, project_id: str = "default", task_id: str = ""
) -> str:
    """与同项目同 URL 历史版本比对；内容变化时写 data_versions，返回旧数据 id。"""
    if not content:
        return ""
    try:
        db = _get_db()
        # 取同项目同 URL 的最新版本比对（跨项目不互相比较）
        latest = db.list(
            "crawled_data", filters={"url": page_url, "project_id": project_id},
            order_by="created_at", limit=1, exclude=("raw_html",),
        )
        prev = latest[0] if latest else None
        if not prev or not prev.get("dom_hash") or prev["dom_hash"] == new_hash:
            return ""
        versions = db.count("data_versions", filters={"crawled_data_id": prev["id"]})
        db.insert("data_versions", {
            "id": str(uuid.uuid4()),
            "crawled_data_id": prev["id"],
            "field_name": "content",
            "old_value": (prev.get("content") or "")[:2000],
            "new_value": content[:2000],
            "version_number": versions + 1,
            "project_id": project_id,
            "task_id": task_id,
            "created_at": utcnow(),
        })
        logger.info(f"site change detected: {page_url} (v{versions + 1})")
        return prev["id"]
    except Exception as e:
        logger.debug(f"change detection skipped for {page_url}: {e}")
        return ""


def _persist_page(
    page_url: str,
    title: str,
    content: str,
    raw_html: str = "",
    task_id: str = "",
    method: str = "batch",
    parent_url: str = "",
    project_id: str = "default",
) -> PagePersistenceResult:
    """把抓取到的页面存入 crawled_data 并建立 RAG 索引（同步，executor 中调用）。

    metadata.task_id 记录数据归属，删除任务时据此精确清理，避免误删
    其它任务抓到的同 URL 数据；parent_url 供爬取路径图谱使用。
    同 URL 内容变化时写 data_versions（站点变更监控）。
    """
    data_id = str(uuid.uuid4())
    new_hash = _content_hash(content)
    changed_from = _detect_change(page_url, content, new_hash, project_id, task_id)
    metadata: dict = {}
    if task_id:
        metadata["task_id"] = task_id
    if parent_url:
        metadata["parent_url"] = parent_url
    if changed_from:
        metadata["changed_from"] = changed_from
    try:
        _get_db().insert("crawled_data", {
            "id": data_id,
            "url": page_url,
            "domain": urlparse(page_url).netloc,
            "title": title,
            "content": content,
            "raw_html": raw_html,
            "extracted_data": {},
            "extraction_method": method,
            "dom_hash": new_hash,
            "metadata": metadata,
            "project_id": project_id,
            "index_status": "pending",
            "created_at": utcnow(),
        })
    except Exception as e:
        logger.warning(f"persist batch page failed: {e}")
        return PagePersistenceResult(error="页面未保存：数据库不可用，请检查 MySQL 后重试")
    # 入库成功：异步索引（默认）或同步回退
    if Config.INDEX_ASYNC:
        try:
            from nia.services.indexing import get_index_service

            get_index_service().enqueue(data_id)
            return PagePersistenceResult(data_id=data_id, stored=True, index_pending=True)
        except Exception as e:
            logger.warning(f"enqueue index failed for {page_url}: {e}")
    try:
        from nia.rag.rag_engine import get_rag_engine

        get_rag_engine().index_data(
            url=page_url, title=title, content=content, crawled_data_id=data_id, project_id=project_id
        )
        try:
            _get_db().upsert("crawled_data", {"id": data_id, "index_status": "indexed", "indexed_at": utcnow()})
        except Exception:
            pass
    except Exception as e:
        logger.warning(f"batch page RAG indexing failed for {page_url}: {e}")
        try:
            _get_db().upsert("crawled_data", {"id": data_id, "index_status": "failed", "index_error": str(e)[:500]})
        except Exception:
            pass
        return PagePersistenceResult(data_id=data_id, stored=True, error="正文已保存，但检索索引构建失败；修复模型后可重建索引")
    return PagePersistenceResult(data_id=data_id, stored=True, indexed=True)


class PageSink:
    """按本次任务主键保存字段，避免覆盖其它任务抓到的同 URL 记录。"""

    def __init__(self, task_id: str, method: str, project_id: str = "default"):
        self.task_id = task_id
        self.method = method
        self.project_id = project_id
        self.page_ids: dict[str, str] = {}

    async def on_page(self, page) -> PagePersistenceResult:
        result = await asyncio.to_thread(
            _persist_page, page.url, page.title, page.text, page.html,
            self.task_id, self.method, page.parent_url, self.project_id,
        )
        if result.stored:
            self.page_ids[page.url] = result.data_id
        return result

    async def on_finding(self, finding) -> None:
        data_id = self.page_ids.get(finding.url)
        if not data_id:
            raise RuntimeError("正文尚未保存，无法保存结构化结果")

        def _update():
            db = _get_db()
            table = db.table("crawled_data")
            has_meta = "metadata" in table.c
            has_method = "extraction_method" in table.c
            with db.engine.begin() as conn:
                row = conn.execute(table.select().where(table.c.id == data_id)).mappings().first()
                if not row:
                    raise RuntimeError("页面记录已不存在")
                values = {"extracted_data": finding.data}
                if finding.data and has_method:
                    values["extraction_method"] = "ai"
                if has_meta:
                    meta = dict(row.get("metadata") or {})
                    evidence = getattr(finding, "evidence", None)
                    errors = getattr(finding, "validation_errors", None)
                    summary = getattr(finding, "summary", "")
                    if evidence:
                        meta["extraction_evidence"] = evidence
                    if errors:
                        meta["validation_errors"] = errors
                    if summary:
                        meta["extraction_summary"] = summary
                    values["metadata"] = meta
                result = conn.execute(table.update().where(table.c.id == data_id).values(**values))
                if not result.rowcount:
                    raise RuntimeError("页面记录已不存在")

        await asyncio.to_thread(_update)


def _batch_emit(task_id: str, ev: dict) -> None:
    b = _batches.get(task_id)
    if b is None:
        return
    b["event_seq"] = b.get("event_seq", 0) + 1
    b["events"].append({**ev, "seq": b["event_seq"]})
    if len(b["events"]) > _MAX_HISTORY:
        overflow = len(b["events"]) - _MAX_HISTORY
        del b["events"][:overflow]
        b["dropped"] = b.get("dropped", 0) + overflow


class CrawlCancelled(Exception):
    """用户取消批量爬取时，从进度回调中抛出以中断引擎循环。"""


async def _run_batch(task_id: str, req: "BatchCrawlRequest") -> None:
    from nia.crawler import CrawlConfig, CrawlEngine

    async def cb(ev: dict):
        b = _batches.get(task_id)
        if b is not None and b.get("cancel_requested"):
            raise CrawlCancelled()
        _batch_emit(task_id, ev)

    sink = PageSink(task_id, "batch", getattr(req, "project_id", None) or "default")

    cfg = CrawlConfig(
        max_depth=req.max_depth,
        max_pages=req.max_pages,
        same_domain_only=req.same_domain_only,
        use_js=req.use_js,
        output_schema=list(req.field_schema or []),
    )
    status = "failed"
    stats: dict = {}
    try:
        result = await CrawlEngine(cfg).crawl(
            req.seeds, req.instruction, progress_cb=cb, on_page=sink.on_page, on_finding=sink.on_finding,
        )
        stats = result["stats"]
        _batches[task_id]["stats"] = stats
        _batch_emit(task_id, {"event": "result", **result})
        status = result["status"]
    except CrawlCancelled:
        logger.info(f"batch crawl {task_id} cancelled by user")
        _batch_emit(task_id, {"event": "cancelled"})
        status = "cancelled"
    except Exception as e:
        logger.exception("batch crawl failed")
        _batch_emit(task_id, {"event": "error", "error": str(e)[:300]})
        status = "failed"
    finally:
        b = _batches.get(task_id)
        if b is not None:
            b["status"] = status
        _batch_emit(task_id, {"event": "_eof"})

        # 批量任务落 crawl_tasks：监控统计/时间序列/结果列表/任务中心才有数据。
        # 配置字段（seeds/max_depth/max_pages/retry_of 等）一并保存，供详情展示与重试。
        def _persist_task():
            events = (b or {}).get("events") or []
            pages = stats.get("pages_crawled", sum(1 for e in events if e.get("event") == "page"))
            findings = stats.get("findings", sum(1 for e in events if e.get("event") == "finding"))
            elapsed = next(
                (e.get("elapsed") for e in events if e.get("event") == "done"), None
            )
            _get_db().upsert("crawl_tasks", {
                "task_id": task_id,
                "kind": "batch",
                "url": (req.seeds or [""])[0],
                "seeds": list(req.seeds or []),
                "instruction": req.instruction,
                "use_js": req.use_js,
                "max_depth": req.max_depth,
                "max_pages": req.max_pages,
                "same_domain_only": req.same_domain_only,
                "retry_of": req.retry_of,
                "project_id": getattr(req, "project_id", None) or "default",
                "schema": list(getattr(req, "schema", None) or []),
                "status": status,
                "progress": 100,
                "step": "done",
                "message": f"批量爬取：{pages} 页 / {findings} 发现",
                "stats": stats,
                "domain": urlparse((req.seeds or [""])[0]).netloc,
                "crawl_time_ms": int(float(elapsed) * 1000) if elapsed else None,
                "created_at": (b or {}).get("created_at") or utcnow().isoformat(),
                "finished_at": utcnow().isoformat(),
            })

        try:
            await asyncio.get_running_loop().run_in_executor(None, _persist_task)
        except Exception as e:
            logger.warning(f"persist batch task failed: {e}")
        task_registry.update_status(task_id, status, (stats or {}).get("error", ""))
        slots.release()


@router.post("/batch")
async def create_batch_crawl(req: BatchCrawlRequest, request: Request = None):
    """并发批量 / 整站爬取，立即返回 task_id，进度经 /batch/{id}/stream 推送。"""
    if req.instruction.strip():
        require_llm_configured()
    project_id = require_project(resolve_project_id(request, req.project_id))
    req.project_id = project_id
    idem_key = request.headers.get("idempotency-key") if request is not None else None
    existing = task_registry.lookup("batch", idem_key)
    if existing:
        return task_registry._response_of(existing)
    if not slots.try_acquire():
        raise HTTPException(429, f"同时运行的任务已达上限（{Config.MAX_CONCURRENT_CRAWLS}），请稍后再试")

    task_id = str(uuid.uuid4())
    created_at = utcnow().isoformat()
    initial_doc = {
        "task_id": task_id,
        "kind": "batch",
        "url": req.seeds[0],
        "seeds": list(req.seeds),
        "instruction": req.instruction,
        "use_js": req.use_js,
        "max_depth": req.max_depth,
        "max_pages": req.max_pages,
        "same_domain_only": req.same_domain_only,
        "retry_of": req.retry_of,
        "project_id": project_id,
        "schema": list(req.field_schema or []),
        "status": "running",
        "progress": 0,
        "step": "start",
        "message": "任务已创建，准备抓取",
        "domain": urlparse(req.seeds[0]).netloc,
        "created_at": created_at,
    }
    _batches[task_id] = {
        "status": "running",
        "events": [],
        "dropped": 0,
        "seeds": req.seeds,
        "created_at": created_at,
        "project_id": project_id,
        "config": {
            "seeds": list(req.seeds),
            "instruction": req.instruction,
            "use_js": req.use_js,
            "max_depth": req.max_depth,
            "max_pages": req.max_pages,
            "same_domain_only": req.same_domain_only,
            "retry_of": req.retry_of,
            "project_id": project_id,
            "schema": list(req.field_schema or []),
        },
    }
    response = {"task_id": task_id, "status": "running", "seeds": req.seeds, "project_id": project_id}
    dup = task_registry.register(task_id, "batch", project_id, idem_key, response, status="running")
    if dup:
        _batches.pop(task_id, None)
        slots.release()
        return dup
    # 先落初始快照：刷新/重启后任务仍能在任务中心找到（无运行实例时标记为已中断）
    try:
        await asyncio.get_running_loop().run_in_executor(None, _get_db().upsert, "crawl_tasks", initial_doc)
    except Exception as e:
        logger.warning(f"persist initial batch task failed: {e}")
    asyncio.create_task(_run_batch(task_id, req))
    # 只清理已结束的批量任务，避免误删正在跑的任务流
    if len(_batches) > 50:
        finished = [
            tid for tid, b in _batches.items()
            if b.get("status") in ("completed", "partial", "failed", "cancelled")
        ]
        for tid in finished[: len(_batches) - 50]:
            _batches.pop(tid, None)
    return response


@router.post("/batch/{task_id}/cancel")
async def cancel_batch_crawl(task_id: str):
    """请求取消批量爬取任务（引擎在下一个进度回调处停止）。"""
    b = _batches.get(task_id)
    if b is None:
        raise HTTPException(404, "任务不存在或已过期")
    if b.get("status") != "running":
        return {"message": f"任务已结束（{b.get('status')}）", "status": b.get("status")}
    b["cancel_requested"] = True
    return {"message": "已请求取消，任务将在当前批次结束后停止", "status": "cancelling"}


@router.get("/batch/{task_id}/stream")
async def stream_batch(
    task_id: str,
    after: int = Query(0, ge=0),
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
):
    """SSE 推送批量爬取进度（page/finding/done/result）。支持 after / Last-Event-ID 续传。"""
    if task_id not in _batches:
        raise HTTPException(404, "任务不存在或已过期")

    async def event_generator():
        header_cursor = int(last_event_id) if last_event_id and last_event_id.isdigit() else 0
        cursor = max(header_cursor, int(after or 0))
        deadline = time.monotonic() + _STREAM_WALL_LIMIT
        last_activity = time.monotonic()
        while True:
            b = _batches.get(task_id)
            if b is not None:
                for ev in list(b["events"]):
                    if ev["seq"] <= cursor:
                        continue
                    cursor = ev["seq"]
                    if ev.get("event") == "_eof":
                        yield "data: [DONE]\n\n"
                        return
                    yield f"id: {cursor}\ndata: {json.dumps(ev, ensure_ascii=False)}\n\n"
                    last_activity = time.monotonic()
                if b.get("status") in ("completed", "partial", "failed", "cancelled"):
                    yield "data: [DONE]\n\n"
                    return
            if time.monotonic() > deadline:
                yield "event: timeout\ndata: [DONE]\n\n"
                return
            if time.monotonic() - last_activity >= 15:
                yield ": heartbeat\n\n"
                last_activity = time.monotonic()
            await asyncio.sleep(0.3)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
    )


@router.get("/{task_id}")
async def get_task_status(task_id: str):
    """查询单个任务状态。注意：必须注册在 /results 之后。"""
    if task_id in _tasks:
        task = dict(_tasks[task_id])
        task.pop("history", None)
        return task
    b = _batches.get(task_id)
    if b is not None:
        events = b.get("events") or []
        return {
            "task_id": task_id,
            "status": b.get("status"),
            "batch": True,
            "seeds": b.get("seeds"),
            "created_at": b.get("created_at"),
            "stats": b.get("stats"),
            "pages": (b.get("stats") or {}).get("pages_crawled", sum(1 for e in events if e.get("event") == "page")),
            "findings": (b.get("stats") or {}).get("findings", sum(1 for e in events if e.get("event") == "finding")),
            "progress": 100 if b.get("status") in ("completed", "partial", "failed", "cancelled") else 0,
        }
    doc = await asyncio.get_running_loop().run_in_executor(None, _load_task_from_db, task_id)
    if doc:
        doc.pop("history", None)
        return doc
    raise HTTPException(404, "任务不存在")

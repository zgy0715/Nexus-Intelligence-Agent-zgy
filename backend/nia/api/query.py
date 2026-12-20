"""
智能问答 API — RAG 检索 + 普通聊天 自动切换
"""

import asyncio
import json
import logging
import time
import uuid

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.exc import SQLAlchemyError

from nia.utils.config import Config
from nia.utils.timeutil import utcnow
from nia.api.prerequisites import require_llm_configured
from nia.api.projects import resolve_project_id, require_project

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/query", tags=["query"])

# ── 聊天历史配置 ─────────────────────────────────────────────────
CHAT_HISTORY_MAX = 100


def _get_db():
    from nia.storage.database import get_db

    return get_db()


class QueryRequest(BaseModel):
    question: str
    project_id: str | None = Field(None, max_length=64)
    session_id: str | None = Field(None, max_length=64)
    # 仅基于知识库回答：检索无证据时明确说明，不降级普通聊天
    knowledge_only: bool = False

    @field_validator("question")
    @classmethod
    def validate_question(cls, v: str) -> str:
        v = (v or "").strip()
        if not v:
            raise ValueError("问题不能为空")
        if len(v) > 2000:
            raise ValueError("问题过长，最多 2000 字符")
        return v


async def _run_sync(fn, *args):
    """把阻塞调用（MySQL、向量检索）挪出事件循环。"""
    return await asyncio.get_running_loop().run_in_executor(None, fn, *args)


async def _recent_history(project_id: str = "default", session_id: str | None = None) -> list[dict]:
    """同一项目 + 同一会话最近若干轮消息（避免其它主题/会话串上下文）。"""
    def _read() -> list[dict]:
        filters: dict = {"project_id": project_id}
        if session_id:
            filters["session_id"] = session_id
        messages = _get_db().list(
            "chat_history", filters=filters, order_by="created_at",
            limit=Config.QA_HISTORY_MESSAGES, exclude=("sources",),
        )
        messages.reverse()  # 按时间正序
        out = []
        for m in messages:
            role = m.get("role")
            content = (m.get("content") or "").strip()
            if role in ("user", "assistant") and content:
                out.append({"role": role, "content": content[:600]})
        return out

    try:
        return await _run_sync(_read)
    except Exception as e:
        logger.debug(f"load qa history failed: {e}")
        return []


async def _save_history(
    question: str, answer: str, sources: list,
    project_id: str = "default", session_id: str | None = None,
) -> list[str]:
    message_ids: list[str] = []
    session = session_id or uuid.uuid4().hex

    def _write():
        collection = _get_db()
        now = utcnow()
        message_ids.extend([str(uuid.uuid4()), str(uuid.uuid4())])
        collection.insert_many("chat_history", [
            {"id": message_ids[0], "role": "user", "content": question, "sources": None,
             "project_id": project_id, "session_id": session, "created_at": now},
            {"id": message_ids[1], "role": "assistant", "content": answer, "sources": sources,
             "project_id": project_id, "session_id": session, "created_at": now},
        ])
        # 仅修剪当前会话历史，不影响其它项目/会话
        rows = collection.list(
            "chat_history", filters={"project_id": project_id, "session_id": session},
            order_by="created_at", limit=CHAT_HISTORY_MAX * 2 + 20,
        )
        if len(rows) > CHAT_HISTORY_MAX * 2:
            for doc in rows[CHAT_HISTORY_MAX * 2:]:
                collection.delete("chat_history", filters={"id": doc["id"]})

    try:
        await _run_sync(_write)
        return message_ids
    except SQLAlchemyError as e:
        logger.warning(f"Failed to save chat history: {e}")
    except Exception as e:
        logger.warning(f"Failed to save chat history: {e}")
    return []


_rag_backoff_until = 0.0
# RAG 检索超时/失败后的退避时长（秒）：退避期内直接走普通聊天，避免每次请求都干等
RAG_BACKOFF_SECONDS = 300.0


async def _try_rag(question: str, history: list[dict] | None = None, project_id: str = "default", knowledge_only: bool = False) -> dict | None:
    """尝试 RAG 检索。超时/失败/退避期内返回 None（调用方降级为普通聊天）。"""
    global _rag_backoff_until
    if time.monotonic() < _rag_backoff_until:
        logger.debug("RAG 处于退避期，跳过检索")
        return None
    try:
        from nia.rag.rag_engine import aget_rag_engine

        async def _rag_answer(q: str) -> dict:
            # 引擎构造（ONNX 模型加载）与检索都是阻塞调用，放进线程池执行
            engine = await aget_rag_engine()
            return await engine.aquery(q, history=history, project_id=project_id)

        result = await asyncio.wait_for(
            _rag_answer(question), timeout=max(5.0, Config.RAG_TIMEOUT)
        )
        _rag_backoff_until = 0.0
        return result
    except asyncio.TimeoutError:
        _rag_backoff_until = time.monotonic() + RAG_BACKOFF_SECONDS
        logger.warning(
            f"RAG 检索超时（>{Config.RAG_TIMEOUT}s），{int(RAG_BACKOFF_SECONDS)}s 内跳过 RAG 直接聊天"
        )
        return None
    except Exception as e:
        # 检索管线本身出错（模型未下载/FAISS 损坏等）——记录下来，别静默吞掉
        _rag_backoff_until = time.monotonic() + RAG_BACKOFF_SECONDS
        logger.warning(f"RAG 检索失败，降级为普通聊天: {e}")
        return None


@router.post("")
async def query_smart(req: QueryRequest, request: Request):
    """智能问答：先尝试 RAG 检索，相关性不足或检索不可用时降级为普通聊天。"""
    require_llm_configured()
    project_id = require_project(resolve_project_id(request, req.project_id))
    session_id = req.session_id or uuid.uuid4().hex
    question = req.question
    answer = ""
    sources: list = []
    mode = "chat"
    rag_ok = False
    history = await _recent_history(project_id, session_id)

    # 第一步：尝试 RAG 检索（限定当前项目）
    rag_result = await _try_rag(question, history, project_id)
    if rag_result:
        relevance = float(rag_result.get("relevance") or 0.0)
        rag_sources = rag_result.get("sources") or []
        if rag_sources and relevance >= Config.RAG_THRESHOLD:
            answer = rag_result.get("answer") or ""
            sources = rag_sources
            rag_ok = bool(answer.strip())
            mode = "rag"
        else:
            logger.debug(
                "RAG 相关性不足（relevance=%.3f < %.3f, sources=%d），降级为普通聊天",
                relevance, Config.RAG_THRESHOLD, len(rag_sources),
            )

    if not rag_ok and req.knowledge_only:
        answer = "当前知识库中没有找到与该问题足够相关的证据（未命中任何文档）。建议先采集相关来源，或关闭“仅基于知识库”。"
        mode = "insufficient"
    elif not rag_ok:
        # 第二步：降级为普通聊天
        try:
            llm = _get_ai_client()
            answer = await llm.achat(
                [
                    {"role": "system", "content": "你是一个智能助手。用中文回答用户的问题，回答要简洁准确。"},
                    *history,
                    {"role": "user", "content": question},
                ],
                temperature=0.7,
            )
        except Exception as e:
            logger.error(f"LLM chat failed: {e}")
            answer = "抱歉，暂时无法回答你的问题（LLM 服务不可用）。"
            mode = "error"

    await _save_history(question, answer, sources, project_id, session_id)
    return {"answer": answer, "sources": sources, "mode": mode, "project_id": project_id, "session_id": session_id}


@router.post("/stream")
async def query_stream(req: QueryRequest, request: Request):
    """流式问答（SSE）：先发 sources（含混合检索 debug 信息），再逐 token 输出答案。

    按项目限定检索范围；knowledge_only 时无证据不编造。
    结束后落聊天历史（携带 project_id / session_id），并返回消息主键。
    """
    from fastapi.responses import StreamingResponse
    require_llm_configured()
    project_id = require_project(resolve_project_id(request, req.project_id))
    session_id = req.session_id or uuid.uuid4().hex

    async def generator():
        answer_parts: list[str] = []
        sources: list = []
        mode = "chat"
        failed = False
        history = await _recent_history(project_id, session_id)
        try:
            from nia.rag.rag_engine import aget_rag_engine

            # 限制模型加载、检索和回答的总耗时；客户端会保留已经收到的片段。
            async with asyncio.timeout(max(5.0, Config.RAG_TIMEOUT + Config.LLM_TIMEOUT)):
                engine = await aget_rag_engine()
                async for chunk in engine.aquery_stream(
                    req.question, history=history, project_id=project_id,
                    knowledge_only=req.knowledge_only,
                ):
                    if chunk["type"] == "sources":
                        sources = chunk.get("sources") or []
                    elif chunk["type"] == "delta":
                        answer_parts.append(chunk["text"])
                    elif chunk["type"] == "done":
                        mode = chunk.get("mode", mode)
                        continue
                    elif chunk["type"] == "error":
                        failed = True
                    yield f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n"
                    if failed:
                        break
        except asyncio.TimeoutError:
            failed = True
            yield 'data: {"type": "error", "message": "回答超时，已保留收到的内容，请稍后重试"}\n\n'
        except Exception as e:
            failed = True
            logger.warning("stream query failed: %s", e)
            yield 'data: {"type": "error", "message": "检索或模型服务不可用，请检查系统设置后重试"}\n\n'

        answer = "".join(answer_parts)
        if not failed and not answer.strip():
            failed = True
            yield 'data: {"type": "error", "message": "模型没有返回回答，请重试"}\n\n'
        message_ids = (
            await _save_history(req.question, answer, sources, project_id, session_id)
            if not failed else []
        )
        result = {
            "type": "done", "mode": "error" if failed else mode,
            "history_saved": bool(message_ids), "message_ids": message_ids,
            "project_id": project_id, "session_id": session_id,
        }
        yield f"data: {json.dumps(result, ensure_ascii=False)}\n\n"
        yield "data: [DONE]\n\n"

    return StreamingResponse(
        generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
    )


_ai_client = None


def _get_ai_client():
    """进程内共享的 LLM 客户端（连接池复用）。"""
    global _ai_client
    if _ai_client is None:
        from nia.ai.llm_client import LLMClient

        _ai_client = LLMClient()
    return _ai_client


def close_ai_client() -> None:
    global _ai_client
    if _ai_client is not None:
        try:
            _ai_client.close()
        finally:
            _ai_client = None


@router.get("/sessions")
async def list_chat_sessions(request: Request, project_id: str | None = Query(None)):
    """当前项目的会话列表（按最后活动时间倒序）。"""
    pid = resolve_project_id(request, project_id)

    def _read():
        rows = _get_db().list(
            "chat_history", filters={"project_id": pid}, order_by="created_at",
            limit=500, exclude=("sources",),
        )
        sessions: dict[str, dict] = {}
        for m in reversed(rows):  # created_at 倒序 → 反转为正序
            sid = m.get("session_id") or "legacy"
            item = sessions.setdefault(sid, {
                "session_id": sid, "title": "", "count": 0,
                "created_at": None, "updated_at": None,
            })
            item["count"] += 1
            content = (m.get("content") or "").strip()
            if m.get("role") == "user" and content and not item["title"]:
                item["title"] = content[:40]
            ts = m.get("created_at")
            iso = ts.isoformat() if hasattr(ts, "isoformat") else (str(ts) if ts else None)
            if iso:
                item["updated_at"] = iso
                if not item["created_at"]:
                    item["created_at"] = iso
        out = list(sessions.values())
        out.sort(key=lambda x: x.get("updated_at") or "", reverse=True)
        return out

    try:
        return {"sessions": await _run_sync(_read)}
    except SQLAlchemyError as e:
        logger.warning(f"Failed to read chat sessions: {e}")
        raise HTTPException(503, "无法读取会话列表，请检查 MySQL 连接后重试") from e


@router.get("/history")
async def get_chat_history(
    request: Request,
    session_id: str | None = Query(None),
    project_id: str | None = Query(None),
    limit: int = Query(50, ge=1, le=200),
):
    """获取聊天历史（限定项目；给定 session_id 时仅该会话）。"""
    pid = resolve_project_id(request, project_id)

    def _read():
        filters: dict = {"project_id": pid}
        if session_id:
            filters["session_id"] = session_id
        messages = _get_db().list("chat_history", filters=filters, order_by="created_at", limit=limit * 2)
        messages.reverse()
        return messages

    try:
        messages = await _run_sync(_read)
        return {"history": messages, "count": len(messages), "project_id": pid}
    except SQLAlchemyError as e:
        logger.warning(f"Failed to read chat history: {e}")
        raise HTTPException(503, "无法读取聊天历史，请检查 MySQL 连接后重试") from e


@router.delete("/history")
async def clear_chat_history(
    request: Request,
    session_id: str | None = Query(None),
    project_id: str | None = Query(None),
):
    """清空聊天历史：给定 session_id 只删该会话；否则清空当前项目历史。"""
    pid = resolve_project_id(request, project_id)

    def _clear():
        filters: dict = {"project_id": pid}
        if session_id:
            filters["session_id"] = session_id
        return _get_db().delete("chat_history", filters=filters)

    try:
        deleted = await _run_sync(_clear)
        return {"message": "聊天记录已清空", "deleted": deleted, "project_id": pid}
    except SQLAlchemyError as e:
        raise HTTPException(500, f"清空失败: {e}")

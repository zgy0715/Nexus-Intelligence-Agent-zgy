"""数据浏览 / 导出 / 索引状态 / 版本对比 / 提取修正 API。

按项目（知识库）隔离：列表、统计、导出、详情都校验 project_id；
导出支持筛选条件预览、数量核对与超限明确报错（不再静默截断）；
CSV 对公式注入前缀做转义。
"""

from __future__ import annotations

import asyncio
import csv
import io
import json
import logging
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import SQLAlchemyError

from nia.api.projects import resolve_project_id
from nia.storage.database import get_db
from nia.utils.timeutil import utcnow

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/data", tags=["data"])

_MAX_SEARCH_LEN = 100
_MAX_EXPORT_ROWS = 5000
_EXPORT_COLUMNS = ("id", "url", "domain", "title", "extraction_method", "created_at", "content", "extracted_data")


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        raise HTTPException(400, f"时间格式无效: {value}")


def _filters(table, request: Request, *, search: str | None = None, domain: str | None = None,
             index_status: str | None = None, task_id: str | None = None,
             since: str | None = None, until: str | None = None, project_id: str | None = None):
    pid = resolve_project_id(request, project_id)
    conds = [table.c.project_id == pid]
    search = (search or "").strip()[:_MAX_SEARCH_LEN]
    if search:
        escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        conds.append(or_(
            table.c.url.ilike(f"%{escaped}%", escape="\\"),
            table.c.title.ilike(f"%{escaped}%", escape="\\"),
            table.c.domain.ilike(f"%{escaped}%", escape="\\"),
        ))
    if domain:
        conds.append(table.c.domain == domain.strip())
    if index_status:
        conds.append(table.c.index_status == index_status.strip())
    if task_id:
        marker = func.json_unquote(func.json_extract(table.c.metadata, "$.task_id"))
        conds.append(marker == task_id.strip())
    start_dt = _parse_dt(since)
    end_dt = _parse_dt(until)
    if start_dt:
        conds.append(table.c.created_at >= start_dt)
    if end_dt:
        conds.append(table.c.created_at < end_dt)
    return conds, pid


def _csv_safe(value: Any) -> Any:
    """防 CSV 公式注入：以 = + - @ 或制表符开头的字符串前加单引号。"""
    if isinstance(value, str) and value and value[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


@router.get("")
async def get_crawled_data(
    request: Request,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    search: str | None = Query(None, max_length=_MAX_SEARCH_LEN),
    domain: str | None = Query(None, max_length=255),
    index_status: str | None = Query(None, pattern="^(pending|indexing|indexed|failed)$"),
    task_id: str | None = Query(None, max_length=64),
    since: str | None = Query(None, max_length=40),
    until: str | None = Query(None, max_length=40),
    project_id: str | None = Query(None, max_length=64),
):
    def _query() -> dict:
        db = get_db()
        table = db.table("crawled_data")
        conds, pid = _filters(
            table, request, search=search, domain=domain, index_status=index_status,
            task_id=task_id, since=since, until=until, project_id=project_id,
        )
        where = and_(*conds)
        with db.engine.connect() as conn:
            total = int(conn.execute(select(func.count()).select_from(table).where(where)).scalar_one())
            rows = conn.execute(
                select(table).where(where).order_by(table.c.created_at.desc())
                .offset((page - 1) * page_size).limit(page_size)
            ).mappings()
            data = [db.expand(row) for row in rows]
        for item in data:
            item.pop("raw_html", None)
        return {"total": total, "page": page, "page_size": page_size, "data": data, "project_id": pid}

    try:
        return await asyncio.get_running_loop().run_in_executor(None, _query)
    except HTTPException:
        raise
    except SQLAlchemyError as e:
        logger.error(f"Database query failed: {e}")
        raise HTTPException(503, f"数据库不可用: {str(e)[:120]}") from e


def _export_rows(request: Request, **filters) -> tuple[list[dict], int]:
    db = get_db()
    table = db.table("crawled_data")
    conds, _pid = _filters(table, request, **filters)
    where = and_(*conds)
    with db.engine.connect() as conn:
        total = int(conn.execute(select(func.count()).select_from(table).where(where)).scalar_one())
        if total > _MAX_EXPORT_ROWS:
            return [], total
        rows = conn.execute(
            select(*[table.c[c] for c in _EXPORT_COLUMNS]).where(where).order_by(table.c.created_at.asc())
        ).mappings()
        out = [db.expand(row) for row in rows]
    return out, total


@router.get("/export/preview")
async def export_preview(
    request: Request,
    search: str | None = Query(None, max_length=_MAX_SEARCH_LEN),
    domain: str | None = Query(None, max_length=255),
    index_status: str | None = Query(None, pattern="^(pending|indexing|indexed|failed)$"),
    task_id: str | None = Query(None, max_length=64),
    since: str | None = Query(None, max_length=40),
    until: str | None = Query(None, max_length=40),
    project_id: str | None = Query(None, max_length=64),
):
    """导出前预览：返回筛选后的准确条数与是否超过上限。"""
    def _count() -> dict:
        db = get_db()
        table = db.table("crawled_data")
        conds, pid = _filters(
            table, request, search=search, domain=domain, index_status=index_status,
            task_id=task_id, since=since, until=until, project_id=project_id,
        )
        with db.engine.connect() as conn:
            total = int(conn.execute(select(func.count()).select_from(table).where(and_(*conds))).scalar_one())
        return {"total": total, "max_rows": _MAX_EXPORT_ROWS, "too_large": total > _MAX_EXPORT_ROWS, "project_id": pid}

    try:
        return await asyncio.to_thread(_count)
    except HTTPException:
        raise
    except SQLAlchemyError as e:
        raise HTTPException(503, "数据库不可用，无法统计导出数量") from e


@router.get("/export")
async def export_crawled_data(
    request: Request,
    format: str = Query("json", pattern="^(json|csv)$"),
    search: str | None = Query(None, max_length=_MAX_SEARCH_LEN),
    domain: str | None = Query(None, max_length=255),
    index_status: str | None = Query(None, pattern="^(pending|indexing|indexed|failed)$"),
    task_id: str | None = Query(None, max_length=64),
    since: str | None = Query(None, max_length=40),
    until: str | None = Query(None, max_length=40),
    project_id: str | None = Query(None, max_length=64),
):
    """按当前筛选条件导出（JSON / CSV）；超过上限明确报错，不静默截断。"""
    def _build() -> tuple[str, str, int, int]:
        rows, total = _export_rows(
            request, search=search, domain=domain, index_status=index_status,
            task_id=task_id, since=since, until=until, project_id=project_id,
        )
        if total > _MAX_EXPORT_ROWS:
            raise HTTPException(
                400,
                f"筛选结果共 {total} 条，超过单次导出上限 {_MAX_EXPORT_ROWS} 条；"
                "请按项目、搜索词、域名、标题、设备或索引状态缩小范围后再导出。",
            )
        if format == "csv":
            buf = io.StringIO()
            writer = csv.writer(buf)
            writer.writerow(_EXPORT_COLUMNS)
            for r in rows:
                writer.writerow([
                    _csv_safe(
                        json.dumps(r[c], ensure_ascii=False) if c == "extracted_data" and r[c] is not None
                        else (r[c].isoformat() if c == "created_at" and r[c] is not None else r[c])
                    )
                    for c in _EXPORT_COLUMNS
                ])
            return buf.getvalue(), "text/csv; charset=utf-8", len(rows), total
        payload = [
            {
                **r,
                "created_at": r["created_at"].isoformat() if r.get("created_at") is not None else None,
            }
            for r in rows
        ]
        return json.dumps(payload, ensure_ascii=False, indent=2), "application/json; charset=utf-8", len(rows), total

    try:
        body, media, exported, total = await asyncio.get_running_loop().run_in_executor(None, _build)
    except HTTPException:
        raise
    except SQLAlchemyError as e:
        logger.error(f"Database export failed: {e}")
        raise HTTPException(503, f"数据库不可用: {str(e)[:120]}") from e
    if format == "csv":
        body = "\ufeff" + body
    return Response(
        content=body,
        media_type=media,
        headers={
            "Content-Disposition": f'attachment; filename="nia-data-export.{format}"',
            "X-Export-Rows": str(exported),
            "X-Export-Total": str(total),
        },
    )


@router.post("/reindex-failed")
async def reindex_failed(
    request: Request,
    project_id: str | None = Query(None, max_length=64),
):
    """只重试当前项目里索引失败的文档（幂等：重复调用不会生成重复向量）。"""
    pid = resolve_project_id(request, project_id)

    def _failed_ids() -> list[str]:
        db = get_db()
        rows = db.list(
            "crawled_data", filters={"project_id": pid, "index_status": ["failed", "pending"]},
            limit=500, columns=("id",),
        )
        return [r["id"] for r in rows]

    try:
        ids = await asyncio.to_thread(_failed_ids)
    except SQLAlchemyError as e:
        raise HTTPException(503, "数据库不可用，无法读取失败索引") from e
    from nia.services.indexing import get_index_service

    svc = get_index_service()
    for data_id in ids:
        svc.enqueue(data_id)
    return {"queued": len(ids), "project_id": pid}


@router.get("/stats")
async def get_data_stats(request: Request, project_id: str | None = Query(None, max_length=64)):
    """知识库总览统计（按项目）。"""
    def _query() -> dict:
        db = get_db()
        table = db.table("crawled_data")
        pid = resolve_project_id(request, project_id)
        with db.engine.connect() as conn:
            total = int(conn.execute(select(func.count()).select_from(table).where(table.c.project_id == pid)).scalar_one())
            domains = int(conn.execute(select(func.count(func.distinct(table.c.domain))).where(table.c.project_id == pid)).scalar_one())
            chars = int(conn.execute(select(func.coalesce(func.sum(func.char_length(table.c.content)), 0)).where(table.c.project_id == pid)).scalar_one())
            latest = conn.execute(select(func.max(table.c.created_at)).where(table.c.project_id == pid)).scalar_one()
            status_rows = conn.execute(
                select(table.c.index_status, func.count()).where(table.c.project_id == pid).group_by(table.c.index_status)
            ).all()
        status_counts = {str(k or "pending"): int(v) for k, v in status_rows}
        return {
            "total": total,
            "domains": domains,
            "chars": chars,
            "latest": latest.isoformat() if latest else None,
            "project_id": pid,
            "index": {
                "indexed": status_counts.get("indexed", 0),
                "failed": status_counts.get("failed", 0),
                "pending": status_counts.get("pending", 0) + status_counts.get("indexing", 0),
            },
        }

    try:
        return await asyncio.to_thread(_query)
    except SQLAlchemyError as e:
        logger.warning(f"data stats failed: {e}")
        raise HTTPException(503, "数据库不可用")


@router.get("/{data_id}/versions")
async def get_data_versions(data_id: str, request: Request):
    """正文/字段版本变更记录（包含该文档作为新版本时的上一版本变更）。"""
    def _query():
        db = get_db()
        doc = db.get("crawled_data", id=data_id)
        if not doc:
            return None
        ids = [data_id]
        changed_from = (doc.get("metadata") or {}).get("changed_from")
        if changed_from:
            ids = [changed_from]
        rows = []
        for oid in ids:
            rows.extend(db.list("data_versions", filters={"crawled_data_id": oid}, order_by="created_at", limit=50, exclude=("new_value",)))
            # list(exclude) 会把 new_value 去掉，重新取完整值：用单独查询
            rows = []
            rows.extend(db.list("data_versions", filters={"crawled_data_id": oid}, order_by="created_at", limit=50))
        rows.sort(key=lambda r: str(r.get("created_at") or ""))
        out = []
        for r in rows:
            out.append({
                "id": r.get("id"),
                "field_name": r.get("field_name"),
                "version_number": r.get("version_number"),
                "created_at": r["created_at"].isoformat() if hasattr(r.get("created_at"), "isoformat") else r.get("created_at"),
                "old_value": (r.get("old_value") or "")[:2000],
                "new_value": (r.get("new_value") or "")[:2000],
            })
        return out

    try:
        rows = await asyncio.to_thread(_query)
    except SQLAlchemyError as e:
        raise HTTPException(503, "数据库不可用，无法读取版本记录") from e
    if rows is None:
        raise HTTPException(404, "数据不存在")
    return {"data_id": data_id, "versions": rows}


@router.get("/{data_id}")
async def get_crawled_item(data_id: str, request: Request):
    """单条抓取详情（含原始 HTML，供详情弹窗使用）。"""
    def _query():
        doc = get_db().get("crawled_data", id=data_id)
        if doc:
            pid = resolve_project_id(request)
            doc_pid = doc.get("project_id") or "default"
            if pid and pid != doc_pid:
                return None
        return doc

    try:
        doc = await asyncio.get_running_loop().run_in_executor(None, _query)
    except SQLAlchemyError as e:
        logger.error(f"Database query failed: {e}")
        raise HTTPException(503, "数据库不可用，无法读取数据") from e
    if not doc:
        raise HTTPException(404, "数据不存在")
    return doc


class ExtractPatch(BaseModel):
    extracted_data: dict
    note: str = Field("", max_length=500)


@router.patch("/{data_id}/extracted")
async def patch_extracted_data(data_id: str, req: ExtractPatch, request: Request):
    """人工修正结构化字段：写回并记录版本，保留证据。"""
    old: Any = None

    def _update():
        nonlocal old
        db = get_db()
        table = db.table("crawled_data")
        with db.engine.begin() as conn:
            row = conn.execute(table.select().where(table.c.id == data_id)).mappings().first()
            if not row:
                return "missing"
            pid = resolve_project_id(request)
            if pid and (row.get("project_id") or "default") != pid:
                return "missing"
            old = row.get("extracted_data") or {}
            meta = dict(row.get("metadata") or {})
            meta["manual_correction"] = {"at": utcnow().isoformat(), "note": req.note}
            conn.execute(
                table.update().where(table.c.id == data_id).values(extracted_data=req.extracted_data, metadata=meta)
            )
            versions = db.count("data_versions", filters={"crawled_data_id": data_id})
            conn.execute(db.table("data_versions").insert().values(
                id=__import__("uuid").uuid4().hex,
                crawled_data_id=data_id,
                field_name="extracted_data",
                old_value=json.dumps(old, ensure_ascii=False)[:2000],
                new_value=json.dumps(req.extracted_data, ensure_ascii=False)[:2000],
                version_number=versions + 1,
                project_id=row.get("project_id") or "default",
                created_at=utcnow(),
            ))
            updated = conn.execute(table.select().where(table.c.id == data_id)).mappings().first()
            return db.expand(updated)

    try:
        result = await asyncio.to_thread(_update)
    except Exception as e:
        raise HTTPException(503, f"保存失败: {e}") from e
    if result == "missing":
        raise HTTPException(404, "数据不存在")
    if isinstance(result, dict):
        result.pop("raw_html", None)
        return result
    raise HTTPException(500, "保存失败")


class ReextractRequest(BaseModel):
    instruction: str | None = Field(None, max_length=2000)


@router.post("/{data_id}/reextract")
async def reextract_data(data_id: str, request: Request, req: ReextractRequest | None = None):
    """用保存的正文重新做结构化提取（可覆盖指令），写回字段并记录版本。"""
    from nia.api.prerequisites import require_llm_configured
    require_llm_configured()

    def _load():
        return get_db().get("crawled_data", id=data_id)

    try:
        doc = await asyncio.to_thread(_load)
    except SQLAlchemyError as e:
        raise HTTPException(503, "数据库不可用") from e
    if not doc:
        raise HTTPException(404, "数据不存在")

    instruction = ((req.instruction if req else None) or "").strip()
    schema: list[dict] = []
    if not instruction:
        task_id = (doc.get("metadata") or {}).get("task_id")
        if task_id:
            try:
                task = await asyncio.to_thread(lambda: get_db().get("crawl_tasks", task_id=task_id))
                if task:
                    instruction = (task.get("instruction") or "").strip()
                    schema = list(task.get("schema") or [])
            except Exception:
                pass
    if not instruction:
        raise HTTPException(409, "该文档没有可用的提取指令，请在请求中提供 instruction")

    from nia.crawler.extractor import StructuredExtractor
    from nia.crawler.models import CrawlConfig, PageContent

    cfg = CrawlConfig(output_schema=schema)
    extractor = StructuredExtractor(cfg)
    try:
        finding = await extractor.extract(
            PageContent(url=doc.get("url") or "", title=doc.get("title") or "", text=doc.get("content") or ""),
            instruction,
        )
    finally:
        await extractor.aclose()
    if not finding.data:
        raise HTTPException(422, finding.summary or "提取失败：模型未返回结构化数据")

    def _save():
        db = get_db()
        table = db.table("crawled_data")
        with db.engine.begin() as conn:
            row = conn.execute(table.select().where(table.c.id == data_id)).mappings().first()
            meta = dict((row or {}).get("metadata") or {})
            if finding.evidence:
                meta["extraction_evidence"] = finding.evidence
            meta["validation_errors"] = finding.validation_errors
            if finding.summary:
                meta["extraction_summary"] = finding.summary
            else:
                meta.pop("extraction_summary", None)
            conn.execute(table.update().where(table.c.id == data_id).values(
                extracted_data=finding.data, metadata=meta, extraction_method="ai"
            ))
            versions = db.count("data_versions", filters={"crawled_data_id": data_id})
            conn.execute(db.table("data_versions").insert().values(
                id=__import__("uuid").uuid4().hex,
                crawled_data_id=data_id,
                field_name="extracted_data",
                old_value=json.dumps((row or {}).get("extracted_data") or {}, ensure_ascii=False)[:2000],
                new_value=json.dumps(finding.data, ensure_ascii=False)[:2000],
                version_number=versions + 1,
                project_id=(row or {}).get("project_id") or "default",
                created_at=utcnow(),
            ))
        return True

    await asyncio.to_thread(_save)
    return {
        "data_id": data_id,
        "extracted_data": finding.data,
        "evidence": finding.evidence,
        "validation_errors": finding.validation_errors,
    }


@router.post("/{data_id}/reindex")
async def reindex_data(data_id: str, request: Request):
    """重新构建单文档索引（幂等：先删旧向量/BM25 再写入）。"""
    def _get():
        doc = get_db().get("crawled_data", id=data_id)
        return doc

    try:
        doc = await asyncio.to_thread(_get)
    except SQLAlchemyError as e:
        raise HTTPException(503, "数据库不可用") from e
    if not doc:
        raise HTTPException(404, "数据不存在")
    from nia.services.indexing import get_index_service

    get_index_service().enqueue(data_id)
    return {"data_id": data_id, "index_status": "pending", "message": "已加入索引队列"}

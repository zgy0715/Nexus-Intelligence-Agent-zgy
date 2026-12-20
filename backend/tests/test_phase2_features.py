"""离线回归：项目/导出/索引/Schema证据/RSS/主题报告/幂等/知识库不足。"""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from nia.api import data as data_api
from nia.api import topics
from nia.crawler.extractor import StructuredExtractor, validate_fields
from nia.crawler.models import CrawlConfig, PageContent
from nia.crawler.rss import parse_feed
from nia.rag.rag_engine import RAGEngine
from nia.services import task_registry


# ── 字段 Schema 校验与证据 ─────────────────────────────────────────


def test_validate_fields_types_and_required():
    schema = [
        {"name": "title", "type": "string", "required": True},
        {"name": "price", "type": "number", "required": False},
        {"name": "in_stock", "type": "boolean"},
        {"name": "tags", "type": "array"},
    ]
    cleaned, errors = validate_fields({"title": "新品", "price": "12.5", "in_stock": "是", "tags": "a"}, schema)
    assert cleaned["price"] == 12.5 and cleaned["in_stock"] is True and cleaned["tags"] == ["a"]
    assert errors == []
    _cleaned, errors = validate_fields({"price": "abc"}, schema)
    assert "缺少必填字段 title" in errors
    assert any("price" in e and "类型" in e for e in errors)


def test_schema_extraction_collects_evidence():
    class LLM:
        async def achat_json(self, messages, **kwargs):
            assert "Fields schema" in messages[1]["content"]
            return {
                "data": {"title": "发布公告", "version": "2.0"},
                "evidence": {"title": "原文：发布公告", "version": "版本 2.0"},
            }
    class Cache:
        async def get(self, *a, **k):
            return None
        async def set(self, *a, **k):
            return None
    cfg = CrawlConfig(output_schema=[
        {"name": "title", "type": "string", "required": True},
        {"name": "version", "type": "string"},
    ])
    extractor = StructuredExtractor(cfg, llm=LLM(), cache=Cache())
    finding = asyncio.run(extractor.extract(PageContent(url="https://example.org", title="t", text="正文 发布公告 版本 2.0"), "提取字段"))
    assert finding.data == {"title": "发布公告", "version": "2.0"}
    assert finding.evidence["title"].startswith("原文")
    assert finding.validation_errors == []


# ── 导出安全与超限 ───────────────────────────────────────────────


def test_csv_formula_injection_is_escaped():
    assert data_api._csv_safe("=cmd|' /C calc'!A0").startswith("'=")
    assert data_api._csv_safe("+1") == "'+1"
    assert data_api._csv_safe("正常文本") == "正常文本"
    assert data_api._csv_safe(12) == 12


def test_export_over_limit_fails_explicitly(monkeypatch):
    monkeypatch.setattr(data_api, "_export_rows", lambda *a, **k: ([], 5001))

    async def call():
        return await data_api.export_crawled_data(SimpleNamespace(headers={}, query_params={}), format="json")

    with pytest.raises(HTTPException) as exc:
        asyncio.run(call())
    assert exc.value.status_code == 400 and "5001" in exc.value.detail and "5000" in exc.value.detail


# ── RSS 解析 ─────────────────────────────────────────────────────


def test_parse_rss_and_atom_feeds():
    rss = """<rss version="2.0"><channel><title>Feed</title>
      <item><title>第一条</title><link>https://example.org/a</link><pubDate>Mon, 01 Dec 2026</pubDate></item>
      <item><title>第二条</title><link>/b</link></item></channel></rss>"""
    items = parse_feed(rss, "https://example.org/feed.xml", limit=5)
    assert [i["url"] for i in items] == ["https://example.org/a", "https://example.org/b"]
    assert items[0]["title"] == "第一条"
    atom = """<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Atom 条目</title>
      <link href="https://example.org/atom-entry"/><updated>2026-12-01T00:00:00Z</updated></entry></feed>"""
    items = parse_feed(atom, "https://example.org/atom.xml")
    assert items and items[0]["url"] == "https://example.org/atom-entry"


# ── 主题报告模板与引用 ───────────────────────────────────────────


def test_topic_report_contains_sources_changes_and_template():
    md = topics._build_report_markdown(
        {"name": "AI 产品更新", "description": "跟踪发布", "keywords": ["模型", "API"], "report_template": "重点：价格变化"},
        [{"url": "https://example.org/news", "title": "新版发布", "content": "发布了新模型"}],
        [{"url": "https://example.org/news", "title": "新版发布", "version_number": 2,
          "old_value": "旧版本内容", "new_value": "新增了 API 说明"}],
        "摘要要点 [来源1]",
    )
    assert "# AI 产品更新 · 情报报告" in md
    assert "[新版发布](https://example.org/news)" in md
    assert "旧版本内容" in md and "新增了 API 说明" in md
    assert "摘要要点 [来源1]" in md
    assert "重点：价格变化" in md and "## 来源" in md


# ── 幂等键注册表 ─────────────────────────────────────────────────


class _MemDB:
    def __init__(self):
        self.tables = {"task_queue": {}}

    def get(self, table, **filters):
        for row in self.tables[table].values():
            if all(row.get(k) == v for k, v in filters.items()):
                return row
        return None

    def insert(self, table, doc):
        for row in self.tables[table].values():
            if doc.get("idempotency_key") and row.get("idempotency_key") == doc.get("idempotency_key"):
                raise RuntimeError("duplicate idempotency key")
        self.tables[table][doc["id"]] = dict(doc)

    def upsert(self, table, doc):
        row = self.tables[table].setdefault(doc["id"], {"id": doc["id"]})
        row.update(doc)

    def list(self, table, **kwargs):
        return list(self.tables[table].values())


def test_idempotency_key_returns_existing_response(monkeypatch):
    db = _MemDB()
    monkeypatch.setattr(task_registry, "_get_db", lambda: db)
    first = task_registry.register("t1", "batch", "default", "click-1", {"task_id": "t1", "status": "running"})
    assert first is None
    dup = task_registry.register("t2", "batch", "default", "click-1", {"task_id": "t2", "status": "running"})
    assert dup and dup["task_id"] == "t1" and dup["deduplicated"] is True
    # 不同 key 正常创建
    assert task_registry.register("t2", "batch", "default", "click-2", {"task_id": "t2", "status": "running"}) is None


# ── 异步索引幂等/失败记录 ────────────────────────────────────────


def test_index_service_records_failed_and_retries_idempotently(monkeypatch):
    from nia.services import indexing

    docs = {"d1": {"id": "d1", "url": "https://example.org", "title": "t", "content": "正文", "project_id": "p1"}}
    statuses = []

    class DB:
        def get(self, table, **kwargs):
            return docs.get(kwargs["id"])
        def upsert(self, table, doc):
            statuses.append(doc)

    monkeypatch.setattr(indexing, "_get_db", lambda: DB())
    calls = []

    class Engine:
        def index_data(self, **kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                raise RuntimeError("embedding offline")
            return 1

    from nia.rag import rag_engine
    monkeypatch.setattr(rag_engine, "get_rag_engine", lambda: Engine())
    svc = indexing.IndexService()
    assert svc.process_sync("d1") is False
    assert any(s["index_status"] == "failed" for s in statuses)
    assert svc.process_sync("d1") is True
    assert statuses[-1]["index_status"] == "indexed"
    assert calls[1]["project_id"] == "p1" and calls[1]["crawled_data_id"] == "d1"


# ── 仅知识库无证据时不编造 ────────────────────────────────────────


def test_knowledge_only_returns_insufficient_without_llm():
    engine = RAGEngine.__new__(RAGEngine)
    async def empty_retrieve(question, project_id=None):
        return {"results": [], "relevance": 0.0, "debug": {}}
    engine.aretrieve = empty_retrieve  # type: ignore[method-assign]
    def no_llm():
        raise AssertionError("LLM should not be called when evidence is insufficient")
    engine._get_llm_client = no_llm  # type: ignore[method-assign]

    async def collect():
        return [c async for c in engine.aquery_stream("没有资料的问题", project_id="p1", knowledge_only=True)]

    events = asyncio.run(collect())
    assert events[-1] == {"type": "done", "mode": "insufficient"}
    assert any("没有找到" in e.get("text", "") for e in events if e["type"] == "delta")

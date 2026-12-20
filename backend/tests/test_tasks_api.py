"""离线回归：统一任务视图、事件分页/过期回退、重启中断识别与按配置重试。"""

import asyncio
from datetime import datetime, timedelta
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy.exc import SQLAlchemyError

from nia.agent.events import AgentEvent
from nia.agent.state import AgentState
from nia.api import agent as agent_api
from nia.api import crawl as crawl_api
from nia.api import tasks
from nia.api.agent import AgentRun
from nia.api.app import app
from nia.crawler.models import CrawlConfig


def request(method, path, **kwargs):
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            return await client.request(method, path, **kwargs)
    return asyncio.run(run())


@pytest.fixture(autouse=True)
def clean_runtime(monkeypatch):
    """隔离进程内运行态与鉴权，避免用例互相影响。"""
    monkeypatch.setattr("nia.utils.config.Config.API_AUTH_TOKEN", "")
    stores = (agent_api._runs, crawl_api._tasks, crawl_api._batches)
    snapshots = [(store, dict(store)) for store in stores]
    for store in stores:
        store.clear()
    try:
        yield
    finally:
        for store, snapshot in snapshots:
            store.clear()
            store.update(snapshot)


@pytest.fixture
def fake_db(monkeypatch):
    class DB:
        def __init__(self):
            self.agents: dict[str, dict] = {}
            self.crawls: dict[str, dict] = {}
            self.agent_list: list[dict] = []
            self.crawl_list: list[dict] = []
            self.fail = False

        def get(self, table, **filters):
            if self.fail:
                raise SQLAlchemyError("offline")
            if table == "agent_runs":
                return self.agents.get(filters.get("run_id"))
            if table == "crawl_tasks":
                return self.crawls.get(filters.get("task_id"))
            return None

        def list(self, table, **kwargs):
            if self.fail:
                raise SQLAlchemyError("offline")
            if table == "agent_runs":
                return list(self.agent_list)
            if table == "crawl_tasks":
                return list(self.crawl_list)
            return []

        def upsert(self, table, doc):
            if self.fail:
                raise SQLAlchemyError("offline")
            if table == "agent_runs":
                self.agents[doc["run_id"]] = doc
            elif table == "crawl_tasks":
                self.crawls[doc["task_id"]] = doc

        def insert(self, table, doc):
            return None

        def count(self, table, **kwargs):
            return 0

    db = DB()
    monkeypatch.setattr(tasks, "_get_db", lambda: db)
    monkeypatch.setattr("nia.storage.database.get_db", lambda: db)
    monkeypatch.setattr(crawl_api, "_get_db", lambda: db)
    return db


# ── 列表 / 详情 ───────────────────────────────────────────────────


def test_task_list_merges_agents_and_crawls_with_effective_status(fake_db):
    now = datetime(2026, 12, 20, 12, 0, 0)
    fake_db.agent_list = [{
        "run_id": "a1", "goal": "跟踪 AI 公告", "seeds": ["https://example.org"],
        "status": "finished", "pages_used": 3, "steps_used": 4, "created_at": now,
        "report": "报告", "findings": [{"title": "t"}],
    }]
    fake_db.crawl_list = [
        {"task_id": "b1", "url": "https://example.org/news", "instruction": "提取标题", "seeds": ["https://example.org/news"],
         "max_pages": 5, "status": "partial", "stats": {"pages_crawled": 2, "pages_stored": 2, "index_errors": 1},
         "created_at": now + timedelta(minutes=1), "message": "批量爬取：2 页 / 0 发现"},
        {"task_id": "s1", "url": "https://example.org/a", "instruction": "标题", "status": "failed",
         "error": "超时", "created_at": now - timedelta(minutes=1)},
    ]
    res = request("GET", "/api/tasks")
    assert res.status_code == 200
    body = res.json()
    assert [t["id"] for t in body["tasks"]] == ["b1", "a1", "s1"]
    assert [t["kind"] for t in body["tasks"]] == ["batch", "agent", "single"]
    assert [t["status"] for t in body["tasks"]] == ["partial", "completed", "failed"]
    assert "report" not in body["tasks"][1] and "findings" not in body["tasks"][1]
    assert body["has_more"] is False
    assert "report" not in body["tasks"][1]


def test_task_list_reports_database_outage(fake_db):
    fake_db.fail = True
    res = request("GET", "/api/tasks")
    assert res.status_code == 503
    assert "数据库" in res.json()["detail"]


def test_task_filters_by_kind_and_status(fake_db):
    now = datetime(2026, 12, 20, 12, 0, 0)
    fake_db.crawl_list = [
        {"task_id": "b1", "kind": "batch", "url": "https://example.org", "status": "completed", "seeds": ["https://example.org"], "created_at": now},
        {"task_id": "s1", "kind": "single", "url": "https://example.org/a", "status": "failed", "created_at": now},
    ]
    res = request("GET", "/api/tasks?kind=single")
    assert [t["id"] for t in res.json()["tasks"]] == ["s1"]
    res = request("GET", "/api/tasks?status=failed")
    assert [t["id"] for t in res.json()["tasks"]] == ["s1"]


def test_restart_leaves_running_rows_as_interrupted_not_infinite_running(fake_db):
    fake_db.agents["a1"] = {
        "run_id": "a1", "goal": "目标", "seeds": ["https://example.org"], "status": "running",
        "task_config": {"goal": "目标", "seeds": ["https://example.org"], "max_pages": 5, "max_depth": 1, "use_js": False},
        "created_at": datetime(2026, 12, 20, 12, 0, 0),
    }
    fake_db.crawls["b1"] = {
        "task_id": "b1", "kind": "batch", "url": "https://example.org", "seeds": ["https://example.org"],
        "max_pages": 3, "status": "running", "created_at": datetime(2026, 12, 20, 12, 0, 0),
    }
    for task_id, kind in (("a1", "agent"), ("b1", "batch")):
        res = request("GET", f"/api/tasks/{task_id}")
        assert res.status_code == 200
        body = res.json()
        assert body["status"] == "interrupted"
        assert body["raw_status"] == "running"
        assert body["can_retry"] is True
        assert body["can_cancel"] is False
        assert body["events"]["streaming"] is False


def test_live_agent_detail_prefers_memory_state(monkeypatch, fake_db):
    state = AgentState(run_id="a-live", goal="跟踪发布", seeds=["https://example.org"])
    state.status = "running"
    state.pages_used = 2
    state.task_config = {"goal": "跟踪发布", "seeds": ["https://example.org"], "max_pages": 8, "max_depth": 2, "use_js": True, "retry_of": "old"}
    run = AgentRun(state=state, config=CrawlConfig(max_pages=8, max_depth=2, use_js=True))
    agent_api._runs["a-live"] = run
    res = request("GET", "/api/tasks/a-live")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "running" and body["can_cancel"] is True
    assert body["config"]["max_pages"] == 8 and body["config"]["max_depth"] == 2 and body["config"]["use_js"] is True
    assert body["retry_of"] == "old"
    assert body["events"]["streaming"] is True
    assert body["summary"]["pages_used"] == 2


# ── 事件回放：分页、过期与快照 ─────────────────────────────────────


def test_agent_events_paginate_and_report_trimmed_buffer(fake_db):
    state = AgentState(run_id="a-live", goal="目标", seeds=["https://example.org"])
    state.status = "finished"
    run = AgentRun(state=state, config=CrawlConfig())
    run.finished = True
    for seq in range(11, 16):
        ev = AgentEvent("thought", {"text": f"t{seq}"})
        ev.seq = seq
        run.events.append(ev)
    run.dropped = 10
    agent_api._runs["a-live"] = run

    first = request("GET", "/api/tasks/a-live/events?after=0&limit=2").json()
    assert [e["seq"] for e in first["events"]] == [11, 12]
    assert first["has_more"] is True and first["next_after"] == 12
    assert first["incomplete"] is True and first["events_expired"] is False
    assert first["status"] == "completed" and first["finished"] is True

    second = request("GET", "/api/tasks/a-live/events?after=12&limit=10").json()
    assert [e["seq"] for e in second["events"]] == [13, 14, 15]
    assert second["has_more"] is False and second["next_after"] == 15


def test_expired_agent_events_fall_back_to_saved_report_not_running(fake_db, monkeypatch):
    class EmptyBus:
        async def read_since(self, *args, **kwargs):
            return []

        async def finished_marker(self, *args, **kwargs):
            return False

    monkeypatch.setattr(agent_api, "_bus", EmptyBus())
    fake_db.agents["a-old"] = {
        "run_id": "a-old", "goal": "历史任务", "seeds": ["https://example.org"], "status": "finished",
        "report": "# 历史报告\n结论", "findings": [{"title": "发现", "url": "https://example.org"}],
        "pages_used": 4, "steps_used": 5, "usage": {"total_tokens": 123},
        "created_at": datetime(2026, 12, 18, 8, 0, 0),
    }
    res = request("GET", "/api/tasks/a-old/events")
    assert res.status_code == 200
    body = res.json()
    assert body["events"] == [] and body["events_expired"] is True and body["events_available"] is False
    assert body["finished"] is True and body["status"] == "completed"
    assert "过期" in body["message"]
    assert body["snapshot"]["report"] == "# 历史报告\n结论"
    assert body["snapshot"]["findings"][0]["title"] == "发现"

    # 详情本身在 48 小时后仍可打开报告与状态，而不是永远运行中
    detail = request("GET", "/api/tasks/a-old").json()
    assert detail["status"] == "completed" and detail["report"].startswith("# 历史报告")


def test_batch_events_paginate_live_and_expire_after_restart(fake_db):
    crawl_api._batches["b1"] = {
        "status": "partial", "created_at": "2026-12-20T12:00:00",
        "config": {"seeds": ["https://example.org"], "instruction": "", "use_js": False, "max_depth": 0, "max_pages": 3, "same_domain_only": True},
        "events": [
            {"seq": 1, "event": "start"},
            {"seq": 2, "event": "page", "url": "https://example.org"},
            {"seq": 3, "event": "page_error", "url": "https://example.org/missing", "error": "HTTP 404"},
            {"seq": 4, "event": "done", "status": "partial"},
            {"seq": 5, "event": "_eof"},
        ],
        "dropped": 0,
    }
    first = request("GET", "/api/tasks/b1/events?after=1&limit=2").json()
    assert [e["seq"] for e in first["events"]] == [2, 3]
    assert first["has_more"] is True and first["next_after"] == 3 and first["events_expired"] is False
    assert first["status"] == "partial" and first["finished"] is True
    rest = request("GET", "/api/tasks/b1/events?after=3&limit=10").json()
    assert [e["seq"] for e in rest["events"]] == [4]
    assert rest["has_more"] is False

    # 模拟进程重启：内存丢失，仅剩数据库快照
    crawl_api._batches.pop("b1")
    fake_db.crawls["b1"] = {
        "task_id": "b1", "kind": "batch", "url": "https://example.org", "seeds": ["https://example.org"],
        "status": "partial", "stats": {"pages_crawled": 1, "page_errors": 1, "pages_stored": 1},
        "created_at": datetime(2026, 12, 20, 12, 0, 0),
    }
    expired = request("GET", "/api/tasks/b1/events").json()
    assert expired["events"] == [] and expired["events_expired"] is True
    assert expired["finished"] is True and expired["status"] == "partial"
    assert expired["snapshot"]["stats"]["page_errors"] == 1
    assert "内存" in expired["message"]


# ── 重试 ───────────────────────────────────────────────────────────


def test_retry_recreates_batch_with_saved_config(fake_db, monkeypatch):
    fake_db.crawls["b-old"] = {
        "task_id": "b-old", "kind": "batch", "url": "https://example.org", "seeds": ["https://example.org", "https://example.org/news"],
        "instruction": "提取标题", "use_js": True, "max_depth": 2, "max_pages": 12, "same_domain_only": False,
        "status": "failed", "error": "数据库不可用", "created_at": datetime(2026, 12, 20, 12, 0, 0),
    }
    create = AsyncMock(return_value={"task_id": "b-new", "status": "running", "seeds": ["https://example.org"]})
    monkeypatch.setattr(crawl_api, "create_batch_crawl", create)
    res = request("POST", "/api/tasks/b-old/retry")
    assert res.status_code == 200
    assert res.json() == {"task_id": "b-new", "kind": "batch", "status": "running", "retry_of": "b-old"}
    req = create.await_args.args[0]
    assert req.seeds == ["https://example.org", "https://example.org/news"]
    assert req.instruction == "提取标题" and req.use_js is True
    assert req.max_depth == 2 and req.max_pages == 12 and req.same_domain_only is False
    assert req.retry_of == "b-old"


def test_retry_agent_reuses_goal_and_budget(fake_db, monkeypatch):
    fake_db.agents["a-old"] = {
        "run_id": "a-old", "goal": "跟踪公告", "seeds": ["https://example.org"], "status": "error",
        "task_config": {"goal": "跟踪公告", "seeds": ["https://example.org"], "max_pages": 10, "max_depth": 3, "use_js": True},
        "created_at": datetime(2026, 12, 20, 12, 0, 0),
    }
    start = AsyncMock(return_value={"run_id": "a-new", "status": "running", "goal": "跟踪公告", "seeds": ["https://example.org"]})
    monkeypatch.setattr(agent_api, "start_agent", start)
    res = request("POST", "/api/tasks/a-old/retry")
    assert res.status_code == 200 and res.json()["task_id"] == "a-new"
    req = start.await_args.args[0]
    assert req.goal == "跟踪公告" and req.seeds == ["https://example.org"]
    assert req.max_pages == 10 and req.max_depth == 3 and req.use_js is True and req.retry_of == "a-old"


def test_retry_rejects_running_task_and_missing_task(fake_db):
    crawl_api._batches["b-live"] = {"status": "running", "events": [], "created_at": "now", "config": {"seeds": ["https://example.org"], "max_pages": 1}}
    res = request("POST", "/api/tasks/b-live/retry")
    assert res.status_code == 409 and "运行" in res.json()["detail"]
    assert request("POST", "/api/tasks/missing/retry").status_code == 404


def test_retry_legacy_task_without_config_is_explicit(fake_db):
    fake_db.crawls["s-legacy"] = {"task_id": "s-legacy", "url": "https://example.org/a", "instruction": "标题", "status": "failed", "retry_of": None}
    # 单页旧数据字段齐全 → 允许重试；缺失 instruction 的旧批量数据则明确拒绝
    fake_db.crawls["b-legacy"] = {"task_id": "b-legacy", "url": "https://example.org", "status": "failed"}
    res = request("POST", "/api/tasks/b-legacy/retry")
    assert res.status_code == 409 and "配置" in res.json()["detail"]


# ── 初始快照落库 ───────────────────────────────────────────────────


def test_agent_start_persists_initial_snapshot_with_config(monkeypatch, fake_db):
    monkeypatch.setattr(agent_api, "require_llm_configured", lambda: None)
    monkeypatch.setattr(agent_api, "is_safe_url", lambda *a, **kw: (True, ""))
    runner = AsyncMock(return_value=None)
    monkeypatch.setattr(agent_api, "_runner", runner)
    res = request("POST", "/api/agent", json={"goal": "跟踪发布", "seeds": ["https://example.org"], "max_pages": 7, "max_depth": 2})
    assert res.status_code == 200
    run_id = res.json()["run_id"]
    saved = fake_db.agents[run_id]
    assert saved["status"] == "running" and saved["pages_used"] == 0
    assert saved["task_config"]["goal"] == "跟踪发布"
    assert saved["task_config"]["seeds"] == ["https://example.org"]
    assert saved["task_config"]["max_pages"] == 7 and saved["task_config"]["max_depth"] == 2

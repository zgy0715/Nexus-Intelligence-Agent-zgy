"""离线回归：任务详情/事件/取消/重试与监控统计均按当前知识库隔离。

背景：列表端点已按项目过滤，但详情类端点曾允许直接按 ID 读到其它项目的任务，
监控统计也一直返回全局口径，导致切换知识库后看到不属于当前项目的数字。
"""

import asyncio
from datetime import datetime

import httpx

from nia.api import agent as agent_api
from nia.api import crawl as crawl_api
from nia.api import monitor
from nia.api import tasks
from nia.api.app import app


def request(method, path, **kwargs):
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            return await client.request(method, path, **kwargs)
    return asyncio.run(run())


def _isolated_runtime(monkeypatch):
    monkeypatch.setattr("nia.utils.config.Config.API_AUTH_TOKEN", "")
    for store in (agent_api._runs, crawl_api._tasks, crawl_api._batches):
        store.clear()


def test_task_detail_events_cancel_and_retry_are_scoped(monkeypatch):
    now = datetime(2026, 12, 20, 12, 0, 0)
    doc = {
        "run_id": "agent-other", "goal": "别的项目的任务", "status": "finished",
        "project_id": "proj-b", "created_at": now, "finished_at": now,
        "task_config": {"goal": "别的项目的任务", "seeds": ["https://example.org"], "project_id": "proj-b"},
    }

    class DB:
        def get(self, table, **filters):
            if table == "projects":
                return {"id": filters.get("id")}
            if table == "agent_runs" and filters.get("run_id") == "agent-other":
                return doc
            return None

        def list(self, table, **kwargs):
            return []

    db = DB()
    _isolated_runtime(monkeypatch)
    monkeypatch.setattr(tasks, "_get_db", lambda: db)
    monkeypatch.setattr("nia.storage.database.get_db", lambda: db)

    # default 项目下按 ID 越界访问：与列表同口径，统一 404
    for path, method in (
        ("/api/tasks/agent-other", "GET"),
        ("/api/tasks/agent-other/events", "GET"),
        ("/api/tasks/agent-other/cancel", "POST"),
        ("/api/tasks/agent-other/retry", "POST"),
    ):
        assert request(method, path).status_code == 404, path

    # 切到所属项目后可读
    r = request("GET", "/api/tasks/agent-other", headers={"X-Project-Id": "proj-b"})
    assert r.status_code == 200
    assert r.json()["project_id"] == "proj-b"


def test_agent_run_list_is_scoped(monkeypatch):
    seen = []

    class DB:
        def list(self, table, *, filters=None, **kwargs):
            seen.append((table, filters))
            return []

    monkeypatch.setattr("nia.storage.database.get_db", lambda: DB())
    monkeypatch.setattr(agent_api, "require_project", lambda pid: pid)
    r = request("GET", "/api/agent?limit=5", headers={"X-Project-Id": "proj-b"})
    assert r.status_code == 200
    assert seen == [("agent_runs", {"project_id": "proj-b"})]


def test_monitor_stats_passes_project_to_report(monkeypatch):
    calls = []

    class Report:
        def get_task_stats(self, project_id=None):
            calls.append(project_id)
            return {"total": 0, "finished": 0, "success_rate": 0, "llm_calls": 0}
        def check_alert(self, project_id=None):
            calls.append(("alert", project_id))
            return None
        def get_domain_stats(self, days=1, project_id=None):
            calls.append(("domains", project_id))
            return []

    monkeypatch.setattr(monitor, "_get_report", lambda: Report())
    monkeypatch.setattr(monitor, "_queue_pending", lambda project_id=None: 0)
    monkeypatch.setattr(monitor, "require_project", lambda pid: pid)

    r = request("GET", "/api/monitor/stats", headers={"X-Project-Id": "proj-b"})
    assert r.status_code == 200
    assert r.json()["project_id"] == "proj-b"
    assert calls == ["proj-b"]

    request("GET", "/api/monitor/alert", headers={"X-Project-Id": "proj-b"})
    request("GET", "/api/monitor/domains?days=7", headers={"X-Project-Id": "proj-b"})
    assert ("alert", "proj-b") in calls and ("domains", "proj-b") in calls

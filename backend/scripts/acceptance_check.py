"""真实环境验收（P0-1）：对运行中的服务执行完整在线闭环并记录结果。

用法（先启动后端，MYSQL_URL 指向隔离测试库如 nia_e2e）：
    python scripts/acceptance_check.py --base http://127.0.0.1:8010 --out ../docs/acceptance-record.json

覆盖：健康/就绪 → 项目隔离 → 幂等提交 → 批量采集(带字段Schema) → 入库/异步索引
→ Agent 采集报告 → RAG 流式问答(引用/仅知识库/无证据) → 导出数量一致
→ 主题订阅（变化检测+报告生成+导出）。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

TERMINAL = {"completed", "partial", "failed", "cancelled", "interrupted"}


class Runner:
    def __init__(self, base: str, project_id: str = "default"):
        self.base = base.rstrip("/")
        self.project_id = project_id
        self.client = httpx.Client(base_url=self.base, timeout=120.0, trust_env=False)
        self.results: list[dict] = []
        self.started = time.time()

    def headers(self, extra: dict | None = None) -> dict:
        h = {"X-Project-Id": self.project_id}
        if extra:
            h.update(extra)
        return h

    def record(self, name: str, ok: bool, detail: Any, elapsed: float | None = None) -> bool:
        self.results.append({
            "name": name, "ok": bool(ok), "elapsed_s": round(elapsed, 2) if elapsed is not None else None,
            "detail": detail,
        })
        print(("PASS " if ok else "FAIL ") + name, json.dumps(detail, ensure_ascii=False)[:300])
        return ok

    def wait_task(self, task_id: str, timeout: float = 240.0) -> dict:
        deadline = time.time() + timeout
        last = {}
        while time.time() < deadline:
            r = self.client.get(f"/api/tasks/{task_id}", headers=self.headers())
            if r.status_code == 200:
                last = r.json()
                if last.get("status") in TERMINAL:
                    return last
            time.sleep(1.2)
        return last

    def wait_indexed(self, data_id: str, timeout: float = 120.0) -> dict:
        deadline = time.time() + timeout
        last = {}
        while time.time() < deadline:
            r = self.client.get(f"/api/data/{data_id}", headers=self.headers())
            if r.status_code == 200:
                last = r.json()
                if last.get("index_status") in ("indexed", "failed"):
                    return last
            time.sleep(1.0)
        return last


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8010")
    ap.add_argument("--out", default="../docs/acceptance-record.json")
    ap.add_argument("--seed-a", default="https://example.com")
    ap.add_argument("--seed-b", default="https://www.iana.org/domains/reserved")
    args = ap.parse_args()

    r = Runner(args.base)
    started_iso = datetime.now(timezone.utc).isoformat()
    run_tag = str(int(time.time()))

    # 1) 健康/就绪
    t0 = time.time()
    health = r.client.get("/api/health").json()
    ready = r.client.get("/api/ready").json()
    r.record("health_ready", ready.get("mysql") is True and ready.get("redis") is True,
             {"health": health, "ready": ready}, time.time() - t0)

    # 2) 创建验收项目（隔离）
    t0 = time.time()
    proj = r.client.post("/api/projects", json={"name": f"验收项目-{int(time.time())}", "description": "acceptance"}).json()
    r.project_id = proj["id"]
    r.record("create_project", bool(proj.get("id")), {"project_id": r.project_id, "name": proj.get("name")}, time.time() - t0)

    # 3) 幂等提交（同 key 两次）
    t0 = time.time()
    idem_headers = r.headers({"Idempotency-Key": f"acceptance-idem-{run_tag}"})
    body = {"seeds": [args.seed_a], "instruction": "", "max_pages": 1, "max_depth": 0, "same_domain_only": True}
    first = r.client.post("/api/crawl/batch", json=body, headers=idem_headers)
    second = r.client.post("/api/crawl/batch", json=body, headers=idem_headers)
    ok_idem = first.status_code == 200 and second.status_code == 200 and first.json()["task_id"] == second.json()["task_id"] and second.json().get("deduplicated") is True
    r.record("idempotent_submit", ok_idem, {"first": first.status_code, "second": second.json() if second.status_code == 200 else second.text[:200]}, time.time() - t0)
    idem_task = r.wait_task(first.json()["task_id"])
    r.record("idem_task_completed", idem_task.get("status") in ("completed", "partial"), {"status": idem_task.get("status"), "summary": idem_task.get("summary")})

    # 4) 批量采集 + 字段 Schema + 异步索引
    t0 = time.time()
    schema = [
        {"name": "title", "type": "string", "required": True, "description": "页面标题"},
        {"name": "summary", "type": "string", "required": True, "description": "一句话摘要"},
    ]
    crawl_resp = r.client.post("/api/crawl/batch", json={
        "seeds": [args.seed_a, args.seed_b],
        "instruction": "提取页面标题和一句话摘要",
        "max_pages": 5, "max_depth": 0, "same_domain_only": True,
        "schema": schema,
    }, headers=r.headers({"Idempotency-Key": f"acceptance-crawl-{run_tag}"}))
    crawl_id = crawl_resp.json()["task_id"]
    crawl_detail = r.wait_task(crawl_id)
    elapsed = time.time() - t0
    summary = crawl_detail.get("summary", {})
    r.record("batch_crawl_with_schema", crawl_detail.get("status") in ("completed", "partial") and summary.get("pages_stored", 0) >= 1,
             {"status": crawl_detail.get("status"), "summary": summary, "error": crawl_detail.get("error")}, elapsed)

    # 等索引
    t0 = time.time()
    data_list = r.client.get("/api/data", headers=r.headers()).json()
    docs = data_list.get("data", [])
    indexed = 0
    index_states = []
    for d in docs[:5]:
        doc = r.wait_indexed(d["id"])
        index_states.append({"id": d["id"][:8], "index_status": doc.get("index_status"), "index_error": doc.get("index_error")})
        if doc.get("index_status") == "indexed":
            indexed += 1
    r.record("async_indexing", indexed >= 1, {"docs": len(docs), "indexed": indexed, "states": index_states}, time.time() - t0)

    # 结构化字段 + 证据
    sample_doc = None
    for d in docs:
        full = r.client.get(f"/api/data/{d['id']}", headers=r.headers()).json()
        if full.get("extracted_data") and full.get("extraction_method") == "ai":
            sample_doc = full
            break
    extracted = (sample_doc or {}).get("extracted_data") or {}
    meta = (sample_doc or {}).get("metadata") or {}
    r.record("structured_schema_evidence", bool(sample_doc) and bool(extracted.get("title")),
             {"extracted": extracted, "evidence_keys": list((meta.get("extraction_evidence") or {}).keys()), "validation_errors": meta.get("validation_errors")})

    # 5) Agent 采集 + 报告
    t0 = time.time()
    agent_resp = r.client.post("/api/agent", json={
        "goal": "收集并总结 Example Domain 页面的用途与说明",
        "seeds": [args.seed_a], "max_pages": 3, "max_depth": 0,
    }, headers=r.headers({"Idempotency-Key": f"acceptance-agent-{run_tag}"}))
    agent_id = agent_resp.json()["run_id"]
    agent_detail = r.wait_task(agent_id, timeout=300)
    r.record("agent_run_report", agent_detail.get("status") in ("completed", "partial") and len(agent_detail.get("report") or "") > 20,
             {"status": agent_detail.get("status"), "pages": (agent_detail.get("summary") or {}).get("pages_used"),
              "findings": len(agent_detail.get("findings") or []), "report_chars": len(agent_detail.get("report") or ""),
              "error": agent_detail.get("error")}, time.time() - t0)

    # Agent 事件可回放
    ev_resp = r.client.get(f"/api/tasks/{agent_id}/events?limit=50", headers=r.headers()).json()
    r.record("agent_events_replay", len(ev_resp.get("events") or []) > 0 or ev_resp.get("events_expired") is True,
             {"events": len(ev_resp.get("events") or []), "expired": ev_resp.get("events_expired"), "finished": ev_resp.get("finished")})

    # 6) RAG 流式问答（带引用，仅基于知识库）
    def stream_query(question: str, session_id: str, knowledge_only: bool = True) -> dict:
        events = []
        with r.client.stream("POST", "/api/query/stream", headers=r.headers(), json={
            "question": question, "session_id": session_id, "knowledge_only": knowledge_only,
        }) as resp:
            for line in resp.iter_lines():
                if line.startswith("data: "):
                    data = line[6:]
                    if data == "[DONE]":
                        break
                    try:
                        events.append(json.loads(data))
                    except json.JSONDecodeError:
                        pass
        sources = next((e.get("sources") for e in events if e.get("type") == "sources"), [])
        answer = "".join(e.get("text", "") for e in events if e.get("type") == "delta")
        done = next((e for e in events if e.get("type") == "done"), {})
        err = next((e.get("message") for e in events if e.get("type") == "error"), "")
        return {"sources": sources, "answer": answer, "mode": done.get("mode"), "history_saved": done.get("history_saved"),
                "message_ids": done.get("message_ids"), "session_id": done.get("session_id"), "error": err}

    t0 = time.time()
    qa_session = f"acceptance-qa-{run_tag}"
    ans = stream_query("Example Domain 页面是做什么用的？它建议在什么场景使用？", qa_session, True)
    r.record("rag_stream_answer_with_sources", ans["mode"] == "rag" and len(ans["sources"]) > 0 and len(ans["answer"]) > 10,
             {"mode": ans["mode"], "sources": len(ans["sources"]), "answer_chars": len(ans["answer"]),
              "first_source": (ans["sources"][0] if ans["sources"] else None), "error": ans["error"]}, time.time() - t0)

    t0 = time.time()
    ans_no = stream_query("量子纠缠在 2026 年的最新实验进展是什么？", qa_session, True)
    r.record("knowledge_only_no_evidence", ans_no["mode"] == "insufficient" and "没有找到" in ans_no["answer"],
             {"mode": ans_no["mode"], "answer": ans_no["answer"][:120], "error": ans_no["error"]}, time.time() - t0)

    history = r.client.get("/api/query/history", params={"session_id": qa_session}, headers=r.headers()).json()
    r.record("chat_session_history", history.get("count", 0) >= 2, {"count": history.get("count")})

    # 7) 导出预览与数量一致
    t0 = time.time()
    preview = r.client.get("/api/data/export/preview", headers=r.headers()).json()
    export_json = r.client.get("/api/data/export", params={"format": "json"}, headers=r.headers())
    export_csv = r.client.get("/api/data/export", params={"format": "csv"}, headers=r.headers())
    exported_rows = len(export_json.json()) if export_json.status_code == 200 else -1
    ok_export = (preview.get("too_large") is False and export_json.status_code == 200 and exported_rows == preview.get("total")
                 and export_json.headers.get("x-export-rows") == str(preview.get("total")))
    r.record("export_counts_match", ok_export, {"preview_total": preview.get("total"), "exported": exported_rows,
                                                "header_rows": export_json.headers.get("x-export-rows"),
                                                "csv_status": export_csv.status_code}, time.time() - t0)

    # 8) 字段人工修正 + 版本记录
    if sample_doc:
        t0 = time.time()
        fixed = dict(extracted)
        fixed["summary"] = (fixed.get("summary") or "") + "（人工补充）"
        patch = r.client.patch(f"/api/data/{sample_doc['id']}/extracted", headers=r.headers(), json={"extracted_data": fixed, "note": "acceptance correction"})
        versions = r.client.get(f"/api/data/{sample_doc['id']}/versions", headers=r.headers()).json()
        r.record("manual_field_correction_versioned", patch.status_code == 200 and len(versions.get("versions") or []) >= 1,
                 {"patch_status": patch.status_code, "versions": len(versions.get("versions") or [])}, time.time() - t0)

    # 9) 主题订阅闭环：创建 → 立即执行 → 报告 → 导出
    t0 = time.time()
    topic_resp = r.client.post("/api/topics", headers=r.headers(), json={
        "name": "AI 产品更新 · 验收", "description": "持续跟踪页面更新",
        "sources": [args.seed_a, args.seed_b], "keywords": ["domain", "IANA"],
        "interval_minutes": 360, "max_pages": 4, "max_depth": 0,
        "report_template": "关注：页面内容变化与新增说明",
    })
    topic = topic_resp.json()
    run_resp = r.client.post(f"/api/topics/{topic['id']}/run", headers=r.headers())
    topic_task = run_resp.json().get("task_id") if run_resp.status_code == 200 else None
    topic_detail = r.wait_task(topic_task, timeout=300) if topic_task else {}
    time.sleep(2)
    reports = r.client.get(f"/api/topics/{topic['id']}/reports", headers=r.headers()).json().get("reports", [])
    report_detail = r.client.get(f"/api/topics/{topic['id']}/reports/{reports[0]['id']}", headers=r.headers()).json() if reports else {}
    export_md = r.client.get(f"/api/topics/{topic['id']}/reports/{reports[0]['id']}/export?format=md", headers=r.headers()) if reports else None
    r.record("topic_subscription_closed_loop",
             topic_resp.status_code == 200 and topic_detail.get("status") in ("completed", "partial") and bool(reports)
             and "## 来源" in (report_detail.get("content") or "") and export_md is not None and export_md.status_code == 200,
             {"topic_id": topic.get("id"), "task_status": topic_detail.get("status"), "reports": len(reports),
              "report_chars": len(report_detail.get("content") or ""), "report_stats": report_detail.get("stats"),
              "export_status": export_md.status_code if export_md is not None else None}, time.time() - t0)

    # 10) 项目隔离：另一个项目看不到本项目的文档/会话/主题
    t0 = time.time()
    other = r.client.post("/api/projects", json={"name": f"隔离检查-{int(time.time())}"}).json()
    other_headers = {"X-Project-Id": other["id"]}
    data_other = r.client.get("/api/data", headers=other_headers).json()
    hist_other = r.client.get("/api/query/history", headers=other_headers).json()
    topics_other = r.client.get("/api/topics", headers=other_headers).json()
    r.record("project_isolation", data_other.get("total") == 0 and hist_other.get("count") == 0 and len(topics_other.get("topics") or []) == 0,
             {"other_data_total": data_other.get("total"), "other_history": hist_other.get("count"), "other_topics": len(topics_other.get("topics") or [])}, time.time() - t0)

    # 清理临时隔离项目（空项目可删）
    try:
        r.client.delete(f"/api/projects/{other['id']}")
    except Exception:
        pass

    passed = sum(1 for x in r.results if x["ok"])
    summary = {
        "started_at": started_iso,
        "finished_at": datetime.now(timezone.utc).isoformat(),
        "base_url": args.base,
        "project_id": r.project_id,
        "duration_s": round(time.time() - r.started, 1),
        "passed": passed,
        "total": len(r.results),
        "results": r.results,
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\\n{passed}/{len(r.results)} checks passed · record -> {out}")
    return 0 if passed == len(r.results) else 1


if __name__ == "__main__":
    sys.exit(main())

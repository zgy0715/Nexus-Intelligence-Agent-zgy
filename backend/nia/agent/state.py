"""自主 Agent 的运行状态。"""

from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass, field

from nia.utils.config import Config
from nia.utils.timeutil import utcnow


@dataclass
class AgentState:
    run_id: str
    goal: str
    seeds: list[str]

    visited: set[str] = field(default_factory=set)
    findings: list[dict] = field(default_factory=list)

    budget_pages: int = field(default_factory=lambda: Config.AGENT_MAX_PAGES)
    budget_steps: int = field(default_factory=lambda: Config.AGENT_MAX_STEPS)
    no_progress_limit: int = field(default_factory=lambda: Config.AGENT_NO_PROGRESS_LIMIT)

    pages_used: int = 0
    steps_used: int = 0
    no_progress_streak: int = 0
    storage_errors: int = 0
    index_errors: int = 0

    status: str = "running"  # running | finished | budget_exhausted | cancelled | error
    report: str = ""
    error: str = ""
    created_at: str = field(default_factory=lambda: utcnow().isoformat())

    # 累计 token 用量（v3：随 finish 落库，agent_runs 的 extra JSON 兜底列承接）
    usage: dict = field(default_factory=lambda: {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0})
    # 任务创建参数快照（落库 extra 列；任务中心详情展示与重试使用）
    task_config: dict = field(default_factory=dict)
    # 所属项目/知识库（个人版多主题隔离）
    project_id: str = "default"

    cancel_flag: asyncio.Event = field(default_factory=asyncio.Event)

    def budget_left(self) -> bool:
        return self.pages_used < self.budget_pages and self.steps_used < self.budget_steps

    def cancel(self) -> None:
        """请求取消（幂等）。真正的取消检查发生在每一步与每个工具调用之前。"""
        self.cancel_flag.set()

    @staticmethod
    def _finding_key(finding: dict) -> tuple[str, ...]:
        """去重键。

        有 url/title 时按 (url, title) 聚合 —— 同一来源的多次提取按
        「更丰富覆盖」合并（旧版把内容哈希掺进键里，导致不同内容的同源
        发现永远不合并、覆盖分支不可达）；二者皆空时退化为内容哈希，
        避免 record_finding 被静默丢弃。
        """
        url = (finding.get("url") or "").strip()
        title = (finding.get("title") or "").strip()
        if url or title:
            return (url, title)
        content = (finding.get("content") or "").strip()
        if not content and finding.get("data") is not None:
            try:
                content = json.dumps(finding["data"], ensure_ascii=False, sort_keys=True)
            except (TypeError, ValueError):
                content = str(finding["data"])
        digest = hashlib.sha1(content.encode("utf-8", "ignore")).hexdigest()[:16] if content else ""
        return ("", "", digest)

    def add_finding(self, finding: dict) -> bool:
        """去重添加 finding。返回是否为新发现。

        同键发现合并：新内容更丰富时覆盖旧条目，否则视为已见。
        """
        key = self._finding_key(finding)
        for i, f in enumerate(self.findings):
            if self._finding_key(f) == key:
                new_len = len((finding.get("content") or "") + str(finding.get("data") or ""))
                old_len = len((f.get("content") or "") + str(f.get("data") or ""))
                if new_len > old_len:
                    self.findings[i] = finding
                return False
        self.findings.append(finding)
        return True

    @property
    def cancelled(self) -> bool:
        return self.cancel_flag.is_set()

    def to_dict(self, max_findings: int | None = None) -> dict:
        findings = self.findings
        if max_findings is not None and len(findings) > max_findings:
            findings = findings[:max_findings]
        return {
            "run_id": self.run_id,
            "goal": self.goal,
            "seeds": self.seeds,
            "status": self.status,
            "pages_used": self.pages_used,
            "steps_used": self.steps_used,
            "storage_errors": self.storage_errors,
            "index_errors": self.index_errors,
            "findings": findings,
            "finding_count": len(self.findings),
            "report": self.report,
            "error": self.error,
            "usage": self.usage,
            "task_config": self.task_config,
            "project_id": self.project_id or "default",
            "created_at": self.created_at,
        }

/**
 * useAgentRun — 自主 Agent 运行状态机。
 *
 * 封装：启动 → SSE 事件流消费 → 状态归约 → 取消 → 历史回放。
 * 事件按后端 seq 递增有序；progress/compaction 归约到面板状态，
 * 其余事件进时间线。回放（loadReplay）静默灌入历史事件，不触发 toast。
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { api } from "@/api/client";
import type { AgentStartParams } from "@/api/client";
import type { AgentEvent, AgentFinding, AgentUsage } from "@/types";
import { agentTerminalStatus, type AgentTerminalStatus } from "@/lib/taskStatus";
import { SSE_RECONNECTING_MESSAGE } from "@/api/errors";

export interface AgentProgress {
  pages_used: number;
  budget_pages: number;
  steps_used: number;
  budget_steps: number;
  findings: number;
  visited: number;
}

export type AgentRunStatus = "idle" | "starting" | "running" | AgentTerminalStatus;

export interface TokenPoint {
  /** Agent 步数（1 起） */
  step: number;
  /** 上下文估算 tokens（触发压缩的启发式估算值） */
  est: number;
  /** 累计消耗 tokens */
  total: number;
}

export interface AgentSnapshot {
  status: AgentRunStatus;
  runId: string | null;
  /** 是否处于历史回放展示 */
  replaying: boolean;
  timeline: AgentEvent[];
  findings: AgentFinding[];
  progress: AgentProgress | null;
  usage: AgentUsage | null;
  /** 当前上下文估算 token（后端 ContextManager 估算） */
  estTokens: number;
  compactions: number;
  compactionSaved: number;
  /** 每步 token 序列（预算仪表的折线图数据源；回放时同样重建） */
  tokenSeries: TokenPoint[];
  /** 发生上下文压缩的步数（折线图竖线标记） */
  compactionSteps: number[];
  report: string;
  finishReason: string;
  error: string;
  /** 非致命提示（如事件回放过期、仅恢复报告快照） */
  notice: string;
}

const INITIAL: AgentSnapshot = {
  status: "idle",
  runId: null,
  replaying: false,
  timeline: [],
  findings: [],
  progress: null,
  usage: null,
  estTokens: 0,
  compactions: 0,
  compactionSaved: 0,
  tokenSeries: [],
  compactionSteps: [],
  report: "",
  finishReason: "",
  error: "",
  notice: "",
};

// 时间线上限：防止超长任务撑爆内存（后端事件有 seq，这里只做展示裁剪）
const MAX_TIMELINE = 600;

export function useAgentRun() {
  const [snapshot, setSnapshot] = useState<AgentSnapshot>(INITIAL);
  const cleanupRef = useRef<(() => void) | null>(null);

  // 卸载时关闭 SSE，避免 EventSource 泄漏
  useEffect(() => () => cleanupRef.current?.(), []);

  const applyEvent = useCallback((e: AgentEvent, opts?: { silent?: boolean }) => {
    setSnapshot((prev) => {
      const next: AgentSnapshot = { ...prev };
      if (next.error === SSE_RECONNECTING_MESSAGE) next.error = "";
      switch (e.type) {
        case "start":
          next.status = "running";
          next.timeline = [...prev.timeline, e].slice(-MAX_TIMELINE);
          break;
        case "progress":
          next.progress = {
            pages_used: e.pages_used,
            budget_pages: e.budget_pages,
            steps_used: e.steps_used,
            budget_steps: e.budget_steps,
            findings: e.findings,
            visited: e.visited,
          };
          if (e.usage) next.usage = e.usage;
          if (typeof e.est_context_tokens === "number") {
            next.estTokens = e.est_context_tokens;
            // 记录每步 token 序列，供预算仪表的折线图展示趋势与压缩拐点
            next.tokenSeries = [
              ...prev.tokenSeries,
              {
                step: e.steps_used,
                est: e.est_context_tokens,
                total: e.usage?.total_tokens ?? prev.usage?.total_tokens ?? 0,
              },
            ].slice(-200);
          }
          break;
        case "compaction":
          next.compactions = e.count;
          next.compactionSaved += e.saved_tokens;
          next.compactionSteps = [
            ...prev.compactionSteps,
            prev.tokenSeries.at(-1)?.step ?? 0,
          ];
          next.timeline = [...prev.timeline, e].slice(-MAX_TIMELINE);
          break;
        case "finding":
          next.findings = [
            ...prev.findings,
            { title: e.title, url: e.url, data: e.data, content: e.content },
          ];
          next.timeline = [...prev.timeline, e].slice(-MAX_TIMELINE);
          break;
        case "finish": {
          next.report = e.report;
          next.finishReason = e.reason;
          next.status = agentTerminalStatus(e.status, prev.status === "error");
          if (e.usage) next.usage = e.usage;
          // finish 携带完整发现列表，兜底补齐（事件丢失时侧栏不残缺）
          if (Array.isArray(e.findings) && e.findings.length > 0) {
            next.findings = e.findings;
          }
          next.timeline = [...prev.timeline, e].slice(-MAX_TIMELINE);
          if (!opts?.silent) {
            if (next.status === "finished") toast.success("Agent 任务完成", { description: e.reason });
            else if (next.status !== "error") toast.info("Agent 任务已结束", { description: e.reason });
          }
          break;
        }
        case "error":
          next.status = "error";
          next.error = e.message;
          next.timeline = [...prev.timeline, e].slice(-MAX_TIMELINE);
          if (!opts?.silent) {
            toast.error("Agent 出错", { description: e.message });
          }
          break;
        default:
          next.timeline = [...prev.timeline, e].slice(-MAX_TIMELINE);
      }
      return next;
    });
  }, []);

  const start = useCallback(
    async (params: AgentStartParams) => {
      cleanupRef.current?.();
      setSnapshot({ ...INITIAL, status: "starting" });
      try {
        const res = await api.startAgent(params);
        setSnapshot((prev) => ({ ...prev, runId: res.run_id, status: "running" }));
        cleanupRef.current = api.subscribeAgent(
          res.run_id,
          (e) => applyEvent(e),
          () => setSnapshot((prev) => (prev.status === "running" ? { ...prev, status: "error", error: "事件流已结束，但没有收到任务最终状态，请查看历史运行" } : prev)),
          (err) => {
            setSnapshot((prev) => ({ ...prev, error: err }));
            toast.error("事件流中断", { description: err });
          },
        );
      } catch (e) {
        const message = e instanceof Error ? e.message : String(e);
        setSnapshot((prev) => ({ ...prev, status: "error", error: message }));
        toast.error("启动失败", { description: message });
      }
    },
    [applyEvent],
  );

  const cancel = useCallback(async () => {
    const runId = snapshot.runId;
    if (!runId) return;
    try {
      await api.cancelAgent(runId);
      toast.info("已请求取消", { description: "Agent 将尽快收尾并生成报告" });
    } catch (e) {
      const message = e instanceof Error ? e.message : String(e);
      toast.error("取消失败", { description: message });
    }
  }, [snapshot.runId]);

  const reset = useCallback(() => {
    cleanupRef.current?.();
    setSnapshot(INITIAL);
  }, []);

  /** 历史回放：分页拉取一次运行的完整事件并静默灌入（报告/发现/时间线全部复原）。
   *  事件过期（>24h）时后端回退已保存的报告与摘要快照，不会停在"运行中"。 */
  const loadReplay = useCallback(
    async (runId: string) => {
      cleanupRef.current?.();
      setSnapshot({ ...INITIAL, status: "starting", replaying: true });
      try {
        const collected: AgentEvent[] = [];
        let replay = await api.getAgentEvents(runId, 0, 500);
        collected.push(...replay.events);
        let lastSeq = replay.events.at(-1)?.seq ?? 0;
        let hasMore = replay.has_more ?? false;
        for (let page = 0; hasMore && page < 50; page += 1) {
          const nextAfter = replay.next_after ?? lastSeq;
          if (nextAfter <= lastSeq && replay.events.length === 0) break;
          replay = await api.getAgentEvents(runId, nextAfter, 500);
          collected.push(...replay.events);
          const nextSeq = replay.events.at(-1)?.seq ?? nextAfter;
          if (nextSeq <= lastSeq && replay.events.length === 0) break;
          lastSeq = nextSeq;
          hasMore = replay.has_more ?? false;
        }
        for (const e of collected) {
          applyEvent(e, { silent: true });
        }
        const snapshot = replay.snapshot;
        const expired = Boolean(replay.events_expired);
        setSnapshot((prev) => {
          const next: AgentSnapshot = {
            ...prev,
            runId,
            replaying: true,
            notice: replay.message || (replay.incomplete ? "部分早期事件已被缓冲裁剪，报告与结果仍完整" : ""),
          };
          if (expired && snapshot) {
            next.report = snapshot.report || prev.report;
            if (Array.isArray(snapshot.findings) && snapshot.findings.length > 0) {
              next.findings = snapshot.findings;
            }
            if (snapshot.error && !next.error) next.error = snapshot.error;
            if (snapshot.usage) next.usage = snapshot.usage;
            next.status = agentTerminalStatus(snapshot.status || replay.status || "finished", Boolean(snapshot.error));
          } else {
            next.status = replay.finished
              ? agentTerminalStatus(replay.status || prev.status, prev.status === "error")
              : "running";
          }
          return next;
        });
      } catch (e) {
        const message = e instanceof Error ? e.message : String(e);
        setSnapshot((prev) => ({ ...prev, status: "error", error: message }));
        toast.error("回放加载失败", { description: message });
      }
    },
    [applyEvent],
  );

  return { snapshot, start, cancel, reset, loadReplay };
}

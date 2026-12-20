/**
 * 任务详情页（/tasks/:taskId）— 刷新/切页/重启后的任务恢复入口。
 *
 * 恢复顺序：以服务端快照为准（GET /api/tasks/:id）→ 分页回放事件
 * （GET /api/tasks/:id/events）→ 若任务仍在运行则从最后 seq 续接 SSE。
 * 事件过期时仍展示已保存的报告/统计/发现，并明确提示事件已过期，不会停在"运行中"。
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import {
  AlertTriangle,
  ArrowLeft,
  Ban,
  Bot,
  Copy,
  Globe,
  Info,
  Loader2,
  RefreshCw,
  RotateCcw,
  Settings2,
} from "lucide-react";
import { toast } from "sonner";
import { api } from "@/api/client";
import type {
  AgentEvent,
  TaskEvent,
  UnifiedTaskDetail,
  UnifiedTaskKind,
} from "@/types";
import {
  TASK_KIND_LABEL,
  describeTaskEvent,
  formatElapsed,
  mergeTaskEvents,
  taskStatusMeta,
} from "@/lib/tasks";
import { SSE_RECONNECTING_MESSAGE } from "@/api/errors";
import { cn, timeAgo } from "@/lib/utils";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { Skeleton } from "@/components/ui/Skeleton";
import { EmptyState } from "@/components/ui/EmptyState";
import { ReportView } from "@/features/agent/ReportView";
import { FindingsPanel } from "@/features/agent/FindingsPanel";
import { Timeline } from "@/features/agent/Timeline";

const EVENT_PAGE_SIZE = 200;
const MAX_EVENT_PAGES = 25;

function StatCard({ label, value }: { label: string; value: string | number }) {
  return (
    <div className="rounded-lg border border-border bg-secondary/30 p-3">
      <p className="text-[11px] text-muted-foreground">{label}</p>
      <p className="mt-0.5 font-mono text-lg font-semibold tabular-nums text-foreground">{value}</p>
    </div>
  );
}

function ConfigPanel({ detail }: { detail: UnifiedTaskDetail }) {
  const cfg = detail.config || {};
  const seeds = Array.isArray(cfg.seeds) ? (cfg.seeds as string[]) : [];
  const url = typeof cfg.url === "string" ? cfg.url : "";
  const goal = typeof cfg.goal === "string" ? cfg.goal : "";
  const instruction = typeof cfg.instruction === "string" ? cfg.instruction : "";
  return (
    <Card className="p-4">
      <h2 className="mb-3 flex items-center gap-1.5 text-sm font-medium text-foreground">
        <Settings2 className="h-3.5 w-3.5 text-brand" /> 任务配置
      </h2>
      <div className="space-y-3 text-xs">
        {goal && (
          <div>
            <p className="text-muted-foreground">目标</p>
            <p className="mt-0.5 whitespace-pre-wrap text-foreground">{goal}</p>
          </div>
        )}
        {instruction && (
          <div>
            <p className="text-muted-foreground">提取指令</p>
            <p className="mt-0.5 whitespace-pre-wrap text-foreground">{instruction}</p>
          </div>
        )}
        {url && seeds.length === 0 && (
          <div>
            <p className="text-muted-foreground">URL</p>
            <a href={url} target="_blank" rel="noreferrer" className="mt-0.5 block break-all font-mono text-brand hover:underline">
              {url}
            </a>
          </div>
        )}
        {seeds.length > 0 && (
          <div>
            <p className="text-muted-foreground">种子 URL（{seeds.length}）</p>
            <ul className="mt-1 space-y-1">
              {seeds.map((s) => (
                <li key={s} className="break-all font-mono text-foreground/80">{s}</li>
              ))}
            </ul>
          </div>
        )}
        <dl className="grid grid-cols-2 gap-2">
          {cfg.max_pages != null && (
            <div>
              <dt className="text-muted-foreground">页数上限</dt>
              <dd className="font-mono text-foreground">{String(cfg.max_pages)}</dd>
            </div>
          )}
          {cfg.max_depth != null && (
            <div>
              <dt className="text-muted-foreground">跟随深度</dt>
              <dd className="font-mono text-foreground">{String(cfg.max_depth)}</dd>
            </div>
          )}
          {cfg.use_js != null && (
            <div>
              <dt className="text-muted-foreground">JS 渲染</dt>
              <dd className="text-foreground">{cfg.use_js ? "开启" : "关闭"}</dd>
            </div>
          )}
          {cfg.same_domain_only != null && (
            <div>
              <dt className="text-muted-foreground">仅同域</dt>
              <dd className="text-foreground">{cfg.same_domain_only ? "是" : "否"}</dd>
            </div>
          )}
        </dl>
      </div>
    </Card>
  );
}

function EventList({ events }: { events: TaskEvent[] }) {
  if (events.length === 0) return null;
  return (
    <ul className="max-h-[520px] divide-y divide-border/60 overflow-auto">
      {events.map((ev) => {
        const info = describeTaskEvent(ev);
        return (
          <li key={ev.seq} className="flex gap-3 px-4 py-2 text-xs">
            <span className="w-10 shrink-0 font-mono text-muted-foreground">#{ev.seq}</span>
            <span className={cn("w-20 shrink-0 font-medium", info.isError ? "text-destructive" : "text-foreground")}>
              {info.label}
            </span>
            <span className={cn("min-w-0 flex-1 break-all", info.isError ? "text-destructive" : "text-muted-foreground")}>
              {info.text}
            </span>
          </li>
        );
      })}
    </ul>
  );
}

export default function TaskDetailPage() {
  const { taskId = "" } = useParams<{ taskId: string }>();
  const navigate = useNavigate();

  const [detail, setDetail] = useState<UnifiedTaskDetail | null>(null);
  const [events, setEvents] = useState<TaskEvent[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [eventsExpired, setEventsExpired] = useState(false);
  const [incomplete, setIncomplete] = useState(false);
  const [banner, setBanner] = useState("");
  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState(false);

  const cleanupRef = useRef<(() => void) | null>(null);
  const cursorRef = useRef(0);
  const actionRef = useRef(false);

  const refreshDetail = useCallback(async (id: string) => {
    try {
      const fresh = await api.getTask(id);
      setDetail(fresh);
      if (!fresh.events.streaming) {
        cleanupRef.current?.();
        cleanupRef.current = null;
      }
      if (fresh.status === "interrupted") {
        setNotice((prev) => prev || "后端已重启或执行实例丢失，任务已中断；可按原配置重试。");
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, []);

  const attachStream = useCallback(
    (id: string, kind: UnifiedTaskKind, after: number) => {
      cleanupRef.current?.();
      const onEvent = (raw: TaskEvent) => {
        const seq = typeof raw.seq === "number" ? raw.seq : 0;
        if (seq > 0 && seq <= cursorRef.current) return;
        if (raw.type === "_eof" || raw.event === "_eof") return;
        if (seq > 0) cursorRef.current = Math.max(cursorRef.current, seq);
        setEvents((prev) => mergeTaskEvents(prev, [raw]));
        setBanner((prev) => (prev === SSE_RECONNECTING_MESSAGE ? "" : prev));
        const terminal =
          kind === "agent"
            ? raw.type === "finish" || raw.type === "error"
            : raw.event === "done" || raw.event === "error" || raw.event === "cancelled";
        if (terminal) void refreshDetail(id);
      };
      const onDone = () => {
        setBanner("");
        void refreshDetail(id);
      };
      const onError = (err: string) => {
        if (err === SSE_RECONNECTING_MESSAGE) {
          setBanner(err);
          return;
        }
        setBanner(err);
        void refreshDetail(id);
      };
      cleanupRef.current =
        kind === "agent"
          ? api.subscribeAgent(id, (e) => onEvent(e as unknown as TaskEvent), onDone, onError, after)
          : api.subscribeBatch(id, (e) => onEvent(e as unknown as TaskEvent), onDone, onError, after);
    },
    [refreshDetail],
  );

  const load = useCallback(
    async (id: string) => {
      if (!id) return;
      cleanupRef.current?.();
      cleanupRef.current = null;
      setLoading(true);
      setError("");
      setNotice("");
      setBanner("");
      setEventsExpired(false);
      setIncomplete(false);
      setEvents([]);
      setDetail(null);
      cursorRef.current = 0;
      try {
        const d = await api.getTask(id);
        setDetail(d);

        let after = 0;
        let collected: TaskEvent[] = [];
        let expired = false;
        let inc = false;
        let msg = "";
        for (let page = 0; page < MAX_EVENT_PAGES; page += 1) {
          const res = await api.getTaskEvents(id, after, EVENT_PAGE_SIZE);
          if (page === 0) {
            expired = res.events_expired;
            inc = res.incomplete;
            msg = res.message || "";
          }
          collected = mergeTaskEvents(collected, res.events);
          if (!res.has_more || res.events.length === 0 || res.next_after <= after) break;
          after = res.next_after;
        }
        setEvents(collected);
        cursorRef.current = collected.at(-1)?.seq ?? 0;
        setEventsExpired(expired);
        setIncomplete(inc);
        setNotice(msg);
        setLoading(false);

        if (d.events.streaming && (d.status === "running" || d.status === "queued")) {
          attachStream(id, d.kind, cursorRef.current);
        }
      } catch (e) {
        setError(e instanceof Error ? e.message : String(e));
        setLoading(false);
      }
    },
    [attachStream],
  );

  useEffect(() => {
    void load(taskId);
    return () => {
      cleanupRef.current?.();
      cleanupRef.current = null;
    };
  }, [taskId, load]);

  const handleCancel = async () => {
    if (!detail || actionRef.current) return;
    actionRef.current = true;
    setBusy(true);
    try {
      if (detail.kind === "agent") await api.cancelAgent(detail.id);
      else await api.cancelBatch(detail.id);
      toast.info("已请求取消", { description: "任务会在当前步骤/批次结束后停止并保存结果" });
    } catch (e) {
      toast.error("取消失败", { description: e instanceof Error ? e.message : String(e) });
    } finally {
      actionRef.current = false;
      setBusy(false);
    }
  };

  const handleRetry = async () => {
    if (!detail || actionRef.current) return;
    actionRef.current = true;
    setBusy(true);
    try {
      const res = await api.retryTask(detail.id);
      toast.success("已按原配置创建新任务");
      navigate(`/tasks/${encodeURIComponent(res.task_id)}`);
    } catch (e) {
      toast.error("重试失败", { description: e instanceof Error ? e.message : String(e) });
    } finally {
      actionRef.current = false;
      setBusy(false);
    }
  };

  const copyConfig = async () => {
    if (!detail) return;
    try {
      await navigator.clipboard.writeText(JSON.stringify(detail.config ?? {}, null, 2));
      setCopied(true);
      toast.success("任务配置已复制");
      setTimeout(() => setCopied(false), 2000);
    } catch {
      toast.error("复制失败：剪贴板不可用");
    }
  };

  if (loading && !detail) {
    return (
      <div className="mx-auto max-w-[1100px] space-y-4 p-4 lg:p-8">
        <Skeleton className="h-8 w-40" />
        <Skeleton className="h-24 w-full" />
        <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_320px]">
          <Skeleton className="h-96" />
          <Skeleton className="h-72" />
        </div>
      </div>
    );
  }

  if (error && !detail) {
    return (
      <div className="mx-auto max-w-[900px] p-4 lg:p-8">
        <Card className="p-6">
          <div role="alert" className="flex items-start gap-2 text-sm text-destructive">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
            <span>无法加载任务：{error}</span>
          </div>
          <div className="mt-4 flex gap-2">
            <Button variant="outline" size="sm" onClick={() => load(taskId)}>
              <RefreshCw className="h-3.5 w-3.5" /> 重试加载
            </Button>
            <Link to="/tasks" className="inline-flex items-center gap-1 rounded-md px-3 py-1.5 text-sm text-brand hover:bg-accent">
              <ArrowLeft className="h-3.5 w-3.5" /> 返回任务中心
            </Link>
          </div>
        </Card>
      </div>
    );
  }

  if (!detail) return null;

  const meta = taskStatusMeta(detail.status);
  const active = detail.status === "running" || detail.status === "queued";
  const summary = detail.summary || {};
  const num = (key: string) => Number(summary[key] ?? 0);
  const anomalies = num("page_errors") + num("storage_errors") + num("index_errors") + num("extraction_errors");
  const agentEvents = events as unknown as AgentEvent[];
  const showExpiredNotice = eventsExpired && !detail.events.streaming;

  return (
    <div className="mx-auto max-w-[1100px] p-4 lg:p-8">
      <Link to="/tasks" className="mb-3 inline-flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground">
        <ArrowLeft className="h-3.5 w-3.5" /> 任务中心
      </Link>

      <div className="mb-5 flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <span className="rounded-full border border-border px-2 py-0.5 text-[11px] text-muted-foreground">
              {TASK_KIND_LABEL[detail.kind]}
            </span>
            <span className={cn("inline-flex items-center gap-1 rounded-full border px-2.5 py-0.5 text-xs", meta.className)}>
              {active && <Loader2 className="h-3 w-3 animate-spin" />}
              {meta.label}
            </span>
            <span className="font-mono text-[11px] text-muted-foreground">{detail.id}</span>
          </div>
          <h1 className="mt-1.5 break-words text-xl font-bold tracking-tight text-foreground lg:text-2xl">
            {detail.title || "（无标题任务）"}
          </h1>
          <p className="mt-1 text-xs text-muted-foreground">
            创建于 {timeAgo(detail.created_at || undefined) || "—"}
            {detail.finished_at ? ` · 结束于 ${timeAgo(detail.finished_at) || detail.finished_at}` : ""}
            {detail.retry_of && (
              <>
                {" · 重试自 "}
                <Link to={`/tasks/${detail.retry_of}`} className="font-mono text-brand hover:underline">
                  {detail.retry_of.slice(0, 8)}
                </Link>
              </>
            )}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button variant="ghost" size="sm" onClick={copyConfig}>
            <Copy className="h-3.5 w-3.5" /> {copied ? "已复制" : "复制配置"}
          </Button>
          <Button variant="outline" size="sm" onClick={() => load(taskId)} disabled={loading}>
            <RefreshCw className={cn("h-3.5 w-3.5", loading && "animate-spin")} /> 刷新
          </Button>
          {detail.can_cancel && (
            <Button variant="destructive" size="sm" onClick={handleCancel} disabled={busy}>
              <Ban className="h-3.5 w-3.5" /> 取消任务
            </Button>
          )}
          {detail.can_retry && (
            <Button size="sm" onClick={handleRetry} disabled={busy}>
              <RotateCcw className="h-3.5 w-3.5" /> 重试任务
            </Button>
          )}
        </div>
      </div>

      {error && (
        <p role="alert" className="mb-3 rounded-lg border border-destructive/30 bg-destructive/5 p-3 text-sm text-destructive">
          {error}
        </p>
      )}
      {banner && (
        <p role="status" className="mb-3 rounded-lg border border-border bg-secondary/50 p-3 text-sm text-muted-foreground">
          {banner}
        </p>
      )}
      {(showExpiredNotice || notice) && (
        <div role="status" className="mb-4 flex items-start gap-2 rounded-lg border border-amber-500/30 bg-amber-500/10 p-3 text-sm text-amber-700 dark:text-amber-400">
          <Info className="mt-0.5 h-4 w-4 shrink-0" />
          <span>
            {notice || "事件记录已过期（默认保留 24 小时），以下展示已保存的任务快照。"}
            {incomplete && !showExpiredNotice && " 部分早期事件已被裁剪。"}
          </span>
        </div>
      )}
      {detail.error && (
        <p role="alert" className="mb-4 rounded-lg border border-destructive/30 bg-destructive/5 p-3 text-sm text-destructive">
          {detail.error}
        </p>
      )}
      {detail.status === "interrupted" && !notice && (
        <p role="alert" className="mb-4 rounded-lg border border-amber-500/30 bg-amber-500/10 p-3 text-sm text-amber-700 dark:text-amber-400">
          后端已重启或执行实例丢失，该任务已中断；可以按原配置重试。
        </p>
      )}

      <div className="grid gap-5 lg:grid-cols-[minmax(0,1fr)_320px]">
        <div className="min-w-0 space-y-4">
          {detail.kind === "agent" && (
            <>
              {detail.report && <ReportView report={detail.report} reason={meta.label} />}
              {agentEvents.length > 0 && (
                <div>
                  <h2 className="mb-2 font-mono text-[11px] uppercase tracking-[0.18em] text-muted-foreground">
                    事件时间线 · {agentEvents.length}
                  </h2>
                  <Card className="p-1">
                    <Timeline events={agentEvents} running={detail.status === "running"} className="h-[420px] px-2 py-2" />
                  </Card>
                </div>
              )}
              {detail.findings.length > 0 && (
                <div>
                  <h2 className="mb-2 font-mono text-[11px] uppercase tracking-[0.18em] text-muted-foreground">
                    发现 · {detail.findings.length}
                  </h2>
                  <Card className="p-3">
                    <FindingsPanel findings={detail.findings} />
                  </Card>
                </div>
              )}
              {!detail.report && agentEvents.length === 0 && detail.findings.length === 0 && (
                <Card>
                  <EmptyState
                    icon={Bot}
                    title={active ? "任务运行中" : "暂无可展示的事件或报告"}
                    description={notice || "事件可能已过期，但任务状态与统计已保留；可按原配置重试。"}
                  />
                </Card>
              )}
            </>
          )}

          {detail.kind === "batch" && (
            <>
              <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
                <StatCard label="已抓取页面" value={num("pages_crawled")} />
                <StatCard label="已保存" value={num("pages_stored")} />
                <StatCard label="已索引" value={num("pages_indexed")} />
                <StatCard label="结构化发现" value={num("findings")} />
                <StatCard label="异常项" value={anomalies} />
                <StatCard label="耗时" value={formatElapsed(summary.elapsed)} />
              </div>
              <Card className="overflow-hidden">
                <div className="flex items-center justify-between border-b border-border px-4 py-2.5">
                  <span className="flex items-center gap-1.5 text-sm font-medium text-foreground">
                    <Globe className="h-3.5 w-3.5 text-brand" /> 任务事件
                    {active && <Loader2 className="h-3 w-3 animate-spin text-brand" />}
                  </span>
                  <span className="font-mono text-[11px] text-muted-foreground">{events.length} 条</span>
                </div>
                {events.length > 0 ? (
                  <EventList events={events} />
                ) : (
                  <EmptyState
                    icon={Globe}
                    title={active ? "正在等待第一批事件" : "事件记录不可回放"}
                    description={notice || "已从数据库恢复任务统计与最终状态。"}
                  />
                )}
              </Card>
            </>
          )}

          {detail.kind === "single" && (
            <>
              <div className="grid grid-cols-2 gap-3 sm:grid-cols-3">
                <StatCard label="进度" value={`${num("progress")}%`} />
                <StatCard label="域名" value={String(summary.domain || "—")} />
                <StatCard label="提取方式" value={String(summary.extraction_method || "—")} />
              </div>
              {detail.extracted_data && Object.keys(detail.extracted_data).length > 0 && (
                <Card className="overflow-hidden">
                  <div className="border-b border-border px-4 py-2.5 text-sm font-medium text-foreground">结构化提取</div>
                  <pre className="max-h-64 overflow-auto bg-secondary/30 p-3 font-mono text-[11px] text-muted-foreground">
                    {JSON.stringify(detail.extracted_data, null, 2)}
                  </pre>
                </Card>
              )}
              <Card className="overflow-hidden">
                <div className="border-b border-border px-4 py-2.5 text-sm font-medium text-foreground">抓取进度记录</div>
                {events.length > 0 ? (
                  <EventList events={events} />
                ) : (
                  <EmptyState
                    icon={Globe}
                    title={active ? "任务正在执行" : "进度事件不可回放"}
                    description={notice || "已从数据库恢复任务状态。"}
                  />
                )}
              </Card>
            </>
          )}
        </div>

        <aside className="space-y-4">
          <ConfigPanel detail={detail} />
          <Card className="p-4 text-xs">
            <h2 className="mb-2 text-sm font-medium text-foreground">事件与恢复</h2>
            <p className="text-muted-foreground">
              事件状态：
              {detail.events.streaming
                ? "实时事件流已连接"
                : showExpiredNotice
                  ? "事件已过期或不可回放，展示保存的任务快照"
                  : "可回放（事件默认保留 24 小时）"}
            </p>
            <p className="mt-2 text-muted-foreground">
              报告、任务状态与统计长期保存在 MySQL；实时事件默认保留 {detail.events.retention_hours || 24} 小时。
            </p>
            {detail.message && <p className="mt-2 text-muted-foreground">{detail.message}</p>}
          </Card>
        </aside>
      </div>
    </div>
  );
}

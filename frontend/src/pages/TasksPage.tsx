/**
 * 任务中心 — 统一查看自主 Agent、批量与单页爬取任务。
 *
 * 刷新/切页/重启后都能在这里找到同一任务：查看详情、复制原配置、按原配置重试。
 * 数据来自 GET /api/tasks（数据库聚合 + 进程内运行态）。
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import {
  AlertCircle,
  Bot,
  CalendarClock,
  Copy,
  FileText,
  Globe,
  ListChecks,
  Loader2,
  RefreshCw,
  RotateCcw,
} from "lucide-react";
import { toast } from "sonner";
import { api } from "@/api/client";
import type { UnifiedTaskKind, UnifiedTaskSummary } from "@/types";
import {
  TASK_KIND_LABEL,
  taskStatusMeta,
  taskSummaryLine,
} from "@/lib/tasks";
import { cn, timeAgo } from "@/lib/utils";
import { PageHeader } from "@/components/PageHeader";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { Skeleton } from "@/components/ui/Skeleton";
import { EmptyState } from "@/components/ui/EmptyState";

const PAGE_SIZE = 20;

const KIND_ICON: Record<UnifiedTaskKind, typeof Bot> = {
  agent: Bot,
  batch: Globe,
  single: FileText,
  schedule: CalendarClock,
};

const KIND_FILTERS: { key: "" | UnifiedTaskKind; label: string }[] = [
  { key: "", label: "全部" },
  { key: "agent", label: "自主 Agent" },
  { key: "batch", label: "批量爬取" },
  { key: "single", label: "单页爬取" },
  { key: "schedule", label: "定时/主题" },
];

export default function TasksPage() {
  const navigate = useNavigate();
  const [kind, setKind] = useState<"" | UnifiedTaskKind>("");
  const [tasks, setTasks] = useState<UnifiedTaskSummary[]>([]);
  const [hasMore, setHasMore] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [retrying, setRetrying] = useState<string | null>(null);
  const retryRef = useRef(false);

  const load = useCallback(
    async (filter: "" | UnifiedTaskKind, offset = 0, append = false) => {
      setLoading(true);
      setError("");
      try {
        const res = await api.listTasks({
          limit: PAGE_SIZE,
          offset,
          kind: filter || undefined,
        });
        setTasks((prev) => (append ? [...prev, ...res.tasks] : res.tasks));
        setHasMore(res.has_more);
      } catch (e) {
        setError(e instanceof Error ? e.message : String(e));
        if (!append) setTasks([]);
      } finally {
        setLoading(false);
      }
    },
    [],
  );

  useEffect(() => {
    void load(kind);
  }, [kind, load]);

  const handleRetry = async (task: UnifiedTaskSummary) => {
    // 连续点击可能在重渲染前触发两次，用 ref 同步兜底，避免重复创建任务
    if (retryRef.current) return;
    retryRef.current = true;
    setRetrying(task.id);
    try {
      const res = await api.retryTask(task.id);
      toast.success("已按原配置创建新任务");
      navigate(`/tasks/${res.task_id}`);
    } catch (e) {
      toast.error("重试失败", { description: e instanceof Error ? e.message : String(e) });
    } finally {
      retryRef.current = false;
      setRetrying(null);
    }
  };

  const handleCopy = async (task: UnifiedTaskSummary) => {
    try {
      await navigator.clipboard.writeText(JSON.stringify(task.config ?? {}, null, 2));
      toast.success("原任务配置已复制");
    } catch {
      toast.error("复制失败：剪贴板不可用");
    }
  };

  return (
    <div className="mx-auto max-w-[1100px] p-4 lg:p-8">
      <PageHeader
        icon={ListChecks}
        eyebrow="任务 · Recovery"
        title="任务中心"
        subtitle="统一查看 Agent、批量与单页任务；刷新、切页或后端重启后仍可恢复状态、查看报告并重试"
        actions={
          <Button variant="outline" size="sm" onClick={() => load(kind, 0, false)} disabled={loading}>
            <RefreshCw className={cn("h-3.5 w-3.5", loading && "animate-spin")} /> 刷新
          </Button>
        }
      />

      <div className="mb-4 flex flex-wrap gap-1 border-b border-border">
        {KIND_FILTERS.map((item) => (
          <button
            key={item.key || "all"}
            type="button"
            onClick={() => {
              setTasks([]);
              setKind(item.key);
            }}
            className={cn(
              "-mb-px border-b-2 px-3 py-2 text-sm transition-colors",
              kind === item.key
                ? "border-brand font-medium text-foreground"
                : "border-transparent text-muted-foreground hover:text-foreground",
            )}
          >
            {item.label}
          </button>
        ))}
      </div>

      {error && (
        <div role="alert" className="mb-4 flex flex-wrap items-center justify-between gap-3 rounded-lg border border-destructive/30 bg-destructive/5 p-3 text-sm text-destructive">
          <span className="flex items-center gap-2">
            <AlertCircle className="h-4 w-4 shrink-0" /> 任务列表加载失败：{error}
          </span>
          <Button variant="outline" size="sm" onClick={() => load(kind)}>
            重新加载
          </Button>
        </div>
      )}

      {loading && tasks.length === 0 ? (
        <div className="space-y-2.5">
          {Array.from({ length: 4 }).map((_, i) => (
            <Skeleton key={i} className="h-[76px] w-full" />
          ))}
        </div>
      ) : !error && tasks.length === 0 ? (
        <EmptyState
          icon={ListChecks}
          title="还没有任务记录"
          description="从「自主 Agent」或「批量爬取」启动一个任务，完成后会出现在这里，可随时恢复查看或重试"
          action={
            <Link to="/agent" className="text-sm text-brand underline underline-offset-2">
              去启动 Agent
            </Link>
          }
        />
      ) : (
        <div className="space-y-2.5">
          {tasks.map((task) => {
            const meta = taskStatusMeta(task.status);
            const KindIcon = KIND_ICON[task.kind] ?? ListChecks;
            const active = task.status === "running" || task.status === "queued";
            return (
              <Card
                key={task.id}
                className="flex flex-wrap items-center gap-3 p-4 transition-colors hover:border-brand/40"
              >
                <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-accent text-accent-foreground">
                  <KindIcon className="h-4 w-4" />
                </span>
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <Link
                      to={`/tasks/${encodeURIComponent(task.id)}`}
                      className="truncate text-sm font-medium text-foreground hover:text-brand hover:underline"
                    >
                      {task.title || "（无标题任务）"}
                    </Link>
                    <span className="rounded-full border border-border px-2 py-0.5 text-[10px] text-muted-foreground">
                      {TASK_KIND_LABEL[task.kind] ?? task.kind}
                    </span>
                    <span className={cn("inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[10px]", meta.className)}>
                      {active && <Loader2 className="h-2.5 w-2.5 animate-spin" />}
                      {meta.label}
                    </span>
                  </div>
                  <p className="mt-1 truncate text-xs text-muted-foreground">
                    {taskSummaryLine(task)}
                    <span className="mx-1.5">·</span>
                    {timeAgo(task.created_at || undefined) || task.created_at || ""}
                    {task.retry_of && <span className="ml-1.5">· 重试自 {task.retry_of.slice(0, 8)}</span>}
                  </p>
                  {(task.error || task.status === "interrupted" || task.status === "partial") && (
                    <p className={cn("mt-1 truncate text-xs", task.status === "partial" || task.status === "interrupted" ? "text-amber-600 dark:text-amber-400" : "text-destructive")}>
                      {task.error || task.message || (task.status === "interrupted" ? "后端重启或执行丢失，任务已中断，可按原配置重试" : "")}
                    </p>
                  )}
                </div>
                <div className="flex shrink-0 items-center gap-1">
                  <Button variant="ghost" size="sm" onClick={() => handleCopy(task)} title="复制原任务配置">
                    <Copy className="h-3.5 w-3.5" /> 配置
                  </Button>
                  {task.can_retry && (
                    <Button
                      variant="outline"
                      size="sm"
                      onClick={() => handleRetry(task)}
                      disabled={retrying === task.id}
                    >
                      {retrying === task.id ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RotateCcw className="h-3.5 w-3.5" />}
                      重试
                    </Button>
                  )}
                  <Link
                    to={`/tasks/${encodeURIComponent(task.id)}`}
                    className="rounded-md px-2.5 py-1.5 text-xs font-medium text-brand hover:bg-accent"
                  >
                    查看详情
                  </Link>
                </div>
              </Card>
            );
          })}
        </div>
      )}

      {hasMore && tasks.length > 0 && (
        <div className="mt-4 flex justify-center">
          <Button
            variant="outline"
            size="sm"
            loading={loading}
            onClick={() => load(kind, tasks.length, true)}
          >
            加载更多
          </Button>
        </div>
      )}
      <p className="mt-4 text-center text-[11px] text-muted-foreground">
        报告、任务状态与统计长期保存在 MySQL；实时事件默认保留 {24} 小时，过期后仍可查看任务快照与报告。
      </p>
    </div>
  );
}

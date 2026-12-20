import type { UnifiedTaskKind, UnifiedTaskStatus } from "@/types";

export const TASK_KIND_LABEL: Record<UnifiedTaskKind, string> = {
  agent: "自主 Agent",
  batch: "批量爬取",
  single: "单页爬取",
  schedule: "定时/主题采集",
};

export const TASK_STATUS_META: Record<UnifiedTaskStatus, { label: string; className: string }> = {
  running: { label: "运行中", className: "text-blue-600 border-blue-500/30 bg-blue-500/10 dark:text-blue-400" },
  queued: { label: "排队中", className: "text-muted-foreground border-border bg-muted" },
  completed: { label: "已完成", className: "text-emerald-600 border-emerald-500/30 bg-emerald-500/10 dark:text-emerald-400" },
  partial: { label: "部分完成", className: "text-amber-600 border-amber-500/30 bg-amber-500/10 dark:text-amber-400" },
  failed: { label: "失败", className: "text-destructive border-destructive/30 bg-destructive/10" },
  cancelled: { label: "已取消", className: "text-muted-foreground border-border bg-muted" },
  interrupted: { label: "已中断", className: "text-amber-700 border-amber-500/30 bg-amber-500/10 dark:text-amber-400" },
};

export function taskStatusMeta(status: string): { label: string; className: string } {
  return TASK_STATUS_META[status as UnifiedTaskStatus] ?? {
    label: status || "未知",
    className: "text-muted-foreground border-border bg-muted",
  };
}

export const BATCH_EVENT_LABEL: Record<string, string> = {
  start: "开始",
  page: "页面",
  page_error: "抓取失败",
  page_duplicate: "重复跳过",
  finding: "结构化发现",
  storage_error: "保存失败",
  index_error: "索引失败",
  extraction_error: "提取失败",
  done: "完成",
  result: "结果汇总",
  cancelled: "已取消",
  error: "错误",
};

/** 任务卡片上的一行摘要（按 kind 取 summary 中的字段） */
export function taskSummaryLine(task: {
  kind: UnifiedTaskKind;
  summary: Record<string, unknown>;
  status: string;
}): string {
  const s = task.summary || {};
  const num = (k: string) => Number(s[k] ?? 0);
  if (task.kind === "agent") {
    return `${num("pages_used")} 页 · ${num("steps_used")} 步 · ${num("finding_count")} 条发现`;
  }
  if (task.kind === "batch" || task.kind === "schedule") {
    const parts = [`${num("pages_crawled")} 页`, `保存 ${num("pages_stored")}`, `索引 ${num("pages_indexed")}`];
    if (num("findings") > 0) parts.push(`${num("findings")} 条发现`);
    const errors = num("page_errors") + num("storage_errors") + num("index_errors") + num("extraction_errors");
    if (errors > 0) parts.push(`${errors} 项异常`);
    return parts.join(" · ");
  }
  const progress = num("progress");
  const domain = String(s.domain ?? "");
  return progress ? `${progress}%${domain ? ` · ${domain}` : ""}` : domain || "—";
}

export function formatElapsed(seconds: unknown): string {
  const n = Number(seconds ?? 0);
  if (!Number.isFinite(n) || n <= 0) return "—";
  return n >= 60 ? `${(n / 60).toFixed(1)} 分钟` : `${n.toFixed(1)} 秒`;
}

export interface TaskEventLike {
  seq: number;
  type?: string;
  event?: string;
  [k: string]: unknown;
}

/** 合并事件流时按 seq 去重并保持升序（分页回放 + 实时 SSE 续接可能重叠） */
export function mergeTaskEvents(existing: TaskEventLike[], incoming: TaskEventLike[]): TaskEventLike[] {
  const map = new Map<number, TaskEventLike>();
  for (const e of existing) if (typeof e.seq === "number") map.set(e.seq, e);
  for (const e of incoming) if (typeof e.seq === "number") map.set(e.seq, e);
  return [...map.values()].sort((a, b) => a.seq - b.seq).slice(-3000);
}

/** 把一条批量 / 单页事件转成人类可读的一行 */
export function describeTaskEvent(ev: TaskEventLike): { label: string; text: string; isError: boolean } {
  const type = String(ev.event ?? ev.type ?? "");
  if (type === "page" || type === "page_duplicate") {
    const title = String(ev.title ?? ev.url ?? "");
    const extra = type === "page"
      ? `${ev.chars ?? 0} 字${ev.stored === false ? " · 未保存" : ""}${ev.indexed === false && ev.stored !== false ? " · 未索引" : ""}`
      : "内容重复已跳过";
    return { label: BATCH_EVENT_LABEL[type] ?? type, text: `${title} — ${extra}`, isError: false };
  }
  if (type === "page_error") return { label: "抓取失败", text: `${ev.url ?? ""} — ${ev.error ?? "抓取失败"}`, isError: true };
  if (type === "storage_error") return { label: "保存失败", text: `${ev.url ?? ""} — ${ev.error ?? "保存失败"}`, isError: true };
  if (type === "index_error") return { label: "索引失败", text: `${ev.url ?? ""} — ${ev.error ?? "索引未就绪"}`, isError: true };
  if (type === "extraction_error") return { label: "提取失败", text: `${ev.url ?? ""} — ${ev.error ?? "提取失败"}`, isError: true };
  if (type === "finding") {
    const fields = ev.fields ?? (ev.data && typeof ev.data === "object" ? Object.keys(ev.data as object).length : 0);
    return { label: "结构化发现", text: `${ev.title ?? ev.url ?? ""} — ${fields} 个字段`, isError: false };
  }
  if (type === "done") {
    return { label: "完成", text: `状态 ${ev.status ?? ""} · ${ev.pages_crawled ?? 0} 页 · ${ev.elapsed ?? 0}s`, isError: ev.status === "failed" };
  }
  if (type === "error") return { label: "错误", text: String(ev.error ?? ev.message ?? "任务失败"), isError: true };
  if (type === "cancelled") return { label: "已取消", text: "用户取消了任务", isError: false };
  if (type === "start") return { label: "开始", text: `开始抓取 ${Array.isArray(ev.seeds) ? ev.seeds.length : 0} 个种子`, isError: false };
  if (type === "fetch" || type === "parse" || type === "ai" || type === "store" || type === "index") {
    return { label: type, text: `${ev.progress != null ? `${ev.progress}% · ` : ""}${ev.message ?? ""}`, isError: false };
  }
  if (ev.message) return { label: BATCH_EVENT_LABEL[type] ?? type, text: String(ev.message), isError: false };
  return { label: BATCH_EVENT_LABEL[type] ?? type, text: String(ev.url ?? ""), isError: false };
}

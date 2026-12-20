/**
 * 数据浏览 — 项目内筛选 / 索引状态 / 导出数量确认 / 字段修正与版本对比。
 */

import { useMemo, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Braces,
  ChevronLeft,
  ChevronRight,
  Database,
  Download,
  ExternalLink,
  FileCode2,
  FileText,
  History,
  RefreshCw,
  Save,
  Search,
  Sparkles,
} from "lucide-react";
import { toast } from "sonner";
import { api } from "@/api/client";
import type { CrawlResult, DataVersion } from "@/types";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { Input } from "@/components/ui/Input";
import { Skeleton } from "@/components/ui/Skeleton";
import { EmptyState } from "@/components/ui/EmptyState";
import { PageHeader } from "@/components/PageHeader";
import { Dialog } from "@/components/Dialog";
import { useDebounce } from "@/hooks/useDebounce";
import { cn, timeAgo } from "@/lib/utils";

function compactNumber(n: number): string {
  if (n >= 100_000_000) return `${(n / 100_000_000).toFixed(1)}亿`;
  if (n >= 10_000) return `${(n / 10_000).toFixed(1)}万`;
  return n.toLocaleString();
}

const PAGE_SIZE = 12;

const INDEX_META: Record<string, { label: string; cls: string }> = {
  indexed: { label: "已索引", cls: "text-emerald-600 border-emerald-500/30 bg-emerald-500/10 dark:text-emerald-400" },
  pending: { label: "待索引", cls: "text-blue-600 border-blue-500/30 bg-blue-500/10 dark:text-blue-400" },
  indexing: { label: "索引中", cls: "text-blue-600 border-blue-500/30 bg-blue-500/10 dark:text-blue-400" },
  failed: { label: "索引失败", cls: "text-destructive border-destructive/30 bg-destructive/10" },
};

function JsonNode({ value, depth = 0 }: { value: unknown; depth?: number }) {
  const [open, setOpen] = useState(depth < 2);
  if (value === null || typeof value !== "object") {
    return (
      <span className={cn(typeof value === "string" ? "text-emerald-600 dark:text-emerald-400" : "text-foreground")}>
        {typeof value === "string" ? `"${value}"` : String(value)}
      </span>
    );
  }
  const isArr = Array.isArray(value);
  const entries = isArr ? value.map((v, i) => [String(i), v] as const) : Object.entries(value as object);
  return (
    <div className={depth > 0 ? "ml-3 border-l pl-2" : ""}>
      <button onClick={() => setOpen((v) => !v)} className="font-mono text-xs text-muted-foreground hover:text-foreground">
        {open ? "▾" : "▸"} {isArr ? `[${entries.length}]` : `{${entries.length}}`}
      </button>
      {open && (
        <div>
          {entries.slice(0, 80).map(([k, v]) => (
            <div key={k} className="font-mono text-xs leading-5">
              <span className="text-sky-600 dark:text-sky-400">{k}</span>
              <span className="text-muted-foreground">: </span>
              <JsonNode value={v} depth={depth + 1} />
            </div>
          ))}
          {entries.length > 80 && <p className="font-mono text-xs text-muted-foreground">…共 {entries.length} 项</p>}
        </div>
      )}
    </div>
  );
}

function VersionsPanel({ dataId }: { dataId: string }) {
  const versionsQuery = useQuery({
    queryKey: ["data-versions", dataId],
    queryFn: () => api.getDataVersions(dataId),
  });
  const versions: DataVersion[] = versionsQuery.data?.versions ?? [];
  if (versionsQuery.isLoading) return <Skeleton className="h-32 w-full" />;
  if (versionsQuery.isError) return <p className="text-sm text-destructive">版本记录加载失败</p>;
  if (versions.length === 0) return <p className="py-6 text-center text-sm text-muted-foreground">暂无版本变更记录</p>;
  return (
    <div className="max-h-[46vh] space-y-3 overflow-auto">
      {versions.map((v) => (
        <div key={v.id} className="rounded-lg border border-border bg-secondary/20 p-3 text-xs">
          <div className="mb-2 flex items-center gap-2 text-muted-foreground">
            <Badge variant="outline">{v.field_name}</Badge>
            <span>版本 v{v.version_number}</span>
            <span>{timeAgo(v.created_at || undefined)}</span>
          </div>
          {v.field_name === "content" ? (
            <div className="grid gap-2 md:grid-cols-2">
              <div><p className="mb-1 text-muted-foreground">变更前</p><pre className="max-h-40 overflow-auto whitespace-pre-wrap rounded bg-card p-2">{v.old_value || "—"}</pre></div>
              <div><p className="mb-1 text-muted-foreground">变更后</p><pre className="max-h-40 overflow-auto whitespace-pre-wrap rounded bg-card p-2">{v.new_value || "—"}</pre></div>
            </div>
          ) : (
            <pre className="max-h-40 overflow-auto whitespace-pre-wrap rounded bg-card p-2">{v.old_value} → {v.new_value}</pre>
          )}
        </div>
      ))}
    </div>
  );
}

function DetailDialog({ item, onClose }: { item: CrawlResult | null; onClose: () => void }) {
  const [tab, setTab] = useState<"data" | "text" | "versions" | "html">("data");
  const [edited, setEdited] = useState("");
  const [saving, setSaving] = useState(false);
  const [reloading, setReloading] = useState(false);
  const queryClient = useQueryClient();
  const detailQuery = useQuery({
    queryKey: ["data-item", item?.id],
    queryFn: () => api.getDataItem(item!.id!),
    enabled: !!item?.id,
  });
  const detail = detailQuery.data;
  const meta = (detail?.metadata || {}) as Record<string, unknown>;
  const evidence = (meta.extraction_evidence || {}) as Record<string, string>;
  const validationErrors = (meta.validation_errors || []) as string[];

  const tabs = [
    { key: "data" as const, label: "结构化数据", icon: Braces },
    { key: "text" as const, label: "正文", icon: FileText },
    { key: "versions" as const, label: "版本对比", icon: History },
    { key: "html" as const, label: "原始 HTML", icon: FileCode2 },
  ];

  const saveExtracted = async () => {
    if (!item?.id) return;
    let parsed: Record<string, unknown>;
    try {
      parsed = JSON.parse(edited || "{}");
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) throw new Error("必须是 JSON 对象");
    } catch (e) {
      toast.error("JSON 格式无效", { description: e instanceof Error ? e.message : String(e) });
      return;
    }
    setSaving(true);
    try {
      await api.patchExtracted(item.id, parsed, "人工修正");
      toast.success("字段已保存，变更已记入版本");
      await queryClient.invalidateQueries({ queryKey: ["data-item", item.id] });
      await queryClient.invalidateQueries({ queryKey: ["data-versions", item.id] });
      await queryClient.invalidateQueries({ queryKey: ["data"] });
    } catch (e) {
      toast.error("保存失败", { description: e instanceof Error ? e.message : String(e) });
    } finally {
      setSaving(false);
    }
  };

  const reextract = async () => {
    if (!item?.id) return;
    setReloading(true);
    try {
      await api.reextractData(item.id);
      toast.success("已按原指令重新提取");
      await queryClient.invalidateQueries({ queryKey: ["data-item", item.id] });
      await queryClient.invalidateQueries({ queryKey: ["data"] });
    } catch (e) {
      toast.error("重新提取失败", { description: e instanceof Error ? e.message : String(e) });
    } finally {
      setReloading(false);
    }
  };

  const reindex = async () => {
    if (!item?.id) return;
    try {
      await api.reindexData(item.id);
      toast.success("已加入索引队列");
      await queryClient.invalidateQueries({ queryKey: ["data-item", item.id] });
    } catch (e) {
      toast.error("重建失败", { description: e instanceof Error ? e.message : String(e) });
    }
  };

  return (
    <Dialog
      open={!!item}
      onClose={onClose}
      title={
        <div className="min-w-0">
          <p className="truncate">{item?.title || item?.url}</p>
          <a href={item?.url} target="_blank" rel="noreferrer" className="flex items-center gap-1 text-xs font-normal text-muted-foreground hover:text-foreground">
            <ExternalLink className="h-3 w-3 shrink-0" />
            <span className="truncate">{item?.url}</span>
          </a>
        </div>
      }
    >
      <div className="mb-3 flex flex-wrap items-center gap-2">
        {item?.domain && <Badge variant="outline">{item.domain}</Badge>}
        {item?.extraction_method && <Badge variant="secondary">{item.extraction_method}</Badge>}
        {item?.index_status && (
          <span className={cn("rounded-full border px-2 py-0.5 text-[10px]", (INDEX_META[item.index_status] || INDEX_META.pending)!.cls)}>
            {(INDEX_META[item.index_status] || INDEX_META.pending)!.label}
          </span>
        )}
        {item?.created_at && <span className="text-xs text-muted-foreground">{timeAgo(item.created_at)}</span>}
      </div>
      {item?.index_status === "failed" && (
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-destructive/30 bg-destructive/5 p-2.5 text-xs text-destructive">
          <span>索引失败：{item.index_error || "未知原因"}</span>
          <Button variant="outline" size="sm" onClick={reindex}>重建索引</Button>
        </div>
      )}

      <div className="mb-4 flex flex-wrap border-b border-border">
        {tabs.map((t) => (
          <button
            key={t.key}
            onClick={() => setTab(t.key)}
            className={cn(
              "-mb-px flex items-center gap-1.5 border-b-2 px-3 py-2 text-xs transition-colors",
              tab === t.key ? "border-brand font-medium text-foreground" : "border-transparent text-muted-foreground hover:text-foreground",
            )}
          >
            <t.icon className="h-3 w-3" /> {t.label}
          </button>
        ))}
      </div>

      {detailQuery.isLoading ? (
        <Skeleton className="h-48 w-full" />
      ) : detailQuery.isError ? (
        <p role="alert" className="py-6 text-sm text-destructive">详情加载失败，请检查连接后重试。</p>
      ) : tab === "data" ? (
        <div className="space-y-3">
          {validationErrors.length > 0 && (
            <div role="alert" className="rounded-lg border border-amber-500/30 bg-amber-500/10 p-2.5 text-xs text-amber-700 dark:text-amber-400">
              字段校验：{validationErrors.join("；")}
            </div>
          )}
          <div className="grid gap-3 md:grid-cols-2">
            <div className="rounded-lg border bg-muted/30 p-3">
              {detail?.extracted_data && Object.keys(detail.extracted_data).length > 0 ? (
                <JsonNode value={detail.extracted_data} />
              ) : (
                <p className="py-6 text-center text-sm text-muted-foreground">无结构化数据</p>
              )}
            </div>
            <div className="rounded-lg border bg-muted/30 p-3">
              <p className="mb-2 text-xs font-medium text-muted-foreground">字段证据（模型引用原文）</p>
              {Object.keys(evidence).length === 0 ? (
                <p className="py-4 text-center text-xs text-muted-foreground">暂无字段级证据（旧任务或未使用 Schema 提取）</p>
              ) : (
                <ul className="space-y-2 text-xs">
                  {Object.entries(evidence).map(([k, v]) => (
                    <li key={k}><span className="font-mono text-brand">{k}</span><p className="mt-0.5 text-muted-foreground">“{v}”</p></li>
                  ))}
                </ul>
              )}
            </div>
          </div>
          <div className="rounded-lg border border-border p-3">
            <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
              <p className="text-xs font-medium text-muted-foreground">人工修正（JSON）</p>
              <div className="flex gap-1.5">
                <Button variant="outline" size="sm" onClick={reextract} disabled={reloading}>
                  <Sparkles className="h-3.5 w-3.5" /> 重新提取
                </Button>
                <Button variant="outline" size="sm" onClick={() => setEdited(JSON.stringify(detail?.extracted_data || {}, null, 2))}>
                  填充当前值
                </Button>
                <Button size="sm" onClick={saveExtracted} loading={saving} disabled={!edited.trim()}>
                  <Save className="h-3.5 w-3.5" /> 保存修正
                </Button>
              </div>
            </div>
            <textarea
              aria-label="人工修正结构化数据"
              value={edited}
              onChange={(e) => setEdited(e.target.value)}
              placeholder="点击「填充当前值」后修改 JSON，再保存修正"
              className="min-h-[100px] w-full resize-y rounded-lg border border-border bg-card p-2 font-mono text-xs"
            />
          </div>
        </div>
      ) : tab === "text" ? (
        <pre className="max-h-[46vh] overflow-auto whitespace-pre-wrap rounded-lg border bg-muted/30 p-3 text-xs leading-relaxed">
          {detail?.content || "（无正文）"}
        </pre>
      ) : tab === "versions" ? (
        <VersionsPanel dataId={item!.id!} />
      ) : (
        <iframe title="原始 HTML 预览" sandbox="" srcDoc={detail?.raw_html || "<p>（无原始 HTML）</p>"} className="h-[46vh] w-full rounded-lg border bg-white" />
      )}
    </Dialog>
  );
}

type ExportDialogState = { format: "json" | "csv"; total: number; max_rows: number; too_large: boolean };

export default function DataPage() {
  const [search, setSearch] = useState("");
  const [domain, setDomain] = useState("");
  const [indexStatus, setIndexStatus] = useState("");
  const [taskId, setTaskId] = useState("");
  const [page, setPage] = useState(1);
  const [selected, setSelected] = useState<CrawlResult | null>(null);
  const [exportDialog, setExportDialog] = useState<ExportDialogState | null>(null);
  const [exportError, setExportError] = useState("");
  const [reindexing, setReindexing] = useState(false);
  const queryClient = useQueryClient();
  const debouncedSearch = useDebounce(search, 300);
  const debouncedDomain = useDebounce(domain, 300);
  const debouncedTask = useDebounce(taskId, 300);

  const filterKey = `${debouncedSearch}|${debouncedDomain}|${indexStatus}|${debouncedTask}`;
  const [lastFilterKey, setLastFilterKey] = useState(filterKey);
  if (filterKey !== lastFilterKey) {
    setLastFilterKey(filterKey);
    setPage(1);
  }
  const filters = useMemo(() => ({
    domain: debouncedDomain || undefined,
    indexStatus: indexStatus || undefined,
    taskId: debouncedTask || undefined,
  }), [debouncedDomain, indexStatus, debouncedTask]);

  const dataQuery = useQuery({
    queryKey: ["data", page, debouncedSearch, debouncedDomain, indexStatus, debouncedTask],
    queryFn: () => api.getData(page, PAGE_SIZE, debouncedSearch || undefined, undefined, filters),
    placeholderData: (prev) => prev,
  });
  const statsQuery = useQuery({ queryKey: ["data-stats"], queryFn: api.getDataStats, refetchInterval: 60_000 });

  const rows = dataQuery.data?.data ?? [];
  const total = dataQuery.data?.total ?? 0;
  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  const stats = statsQuery.data;
  const canExport = !dataQuery.isError && !!dataQuery.data;

  const openExport = async (format: "json" | "csv") => {
    setExportError("");
    try {
      const res = await api.previewExport({ search: debouncedSearch || undefined, ...filters });
      setExportDialog({ format, total: res.total, max_rows: res.max_rows, too_large: res.too_large });
    } catch (e) {
      setExportError(e instanceof Error ? e.message : String(e));
    }
  };

  const retryFailedIndex = async () => {
    if (reindexing) return;
    setReindexing(true);
    try {
      const res = await api.reindexFailed();
      toast.success(`已加入索引队列：${res.queued} 篇`);
      queryClient.invalidateQueries({ queryKey: ["data"] });
      queryClient.invalidateQueries({ queryKey: ["data-stats"] });
    } catch (e) {
      toast.error("重试失败", { description: e instanceof Error ? e.message : String(e) });
    } finally {
      setReindexing(false);
    }
  };

  const exportHref = exportDialog && !exportDialog.too_large
    ? api.dataExportUrl(exportDialog.format, { search: debouncedSearch || undefined, ...filters })
    : "#";

  return (
    <div className="mx-auto max-w-[1440px] p-4 lg:p-8">
      <PageHeader
        icon={Database}
        eyebrow="情报 · Knowledge"
        title="数据浏览"
        subtitle={dataQuery.isError ? "数据暂不可用，请检查数据库连接" : `当前知识库结构化数据（共 ${total} 条）`}
        actions={
          <>
            {(["json", "csv"] as const).map((format) => (
              <Button key={format} variant="outline" size="sm" disabled={!canExport} onClick={() => openExport(format)}>
                <Download className="h-3.5 w-3.5" /> 导出 {format.toUpperCase()}
              </Button>
            ))}
            <Button
              variant="outline"
              size="sm"
              onClick={() => {
                queryClient.invalidateQueries({ queryKey: ["data"] });
                queryClient.invalidateQueries({ queryKey: ["data-stats"] });
              }}
            >
              <RefreshCw className="h-3.5 w-3.5" /> 刷新
            </Button>
          </>
        }
      />

      {exportError && <p role="alert" className="mb-4 rounded-lg border border-destructive/30 bg-destructive/5 p-3 text-sm text-destructive">导出预览失败：{exportError}</p>}

      <div className="mb-4 grid grid-cols-2 gap-3 xl:grid-cols-4">
        {[
          { label: "文档总数", value: (stats?.total ?? 0).toLocaleString(), sub: "已保存的文档" },
          { label: "站点数", value: (stats?.domains ?? 0).toLocaleString(), sub: "去重域名" },
          { label: "正文总字数", value: compactNumber(stats?.chars ?? 0), sub: "提取正文累计" },
          { label: "最近更新", value: stats?.latest ? timeAgo(stats.latest) : "—", sub: "最新采集时间" },
        ].map((c) => (
          <Card key={c.label} className="p-3.5">
            <p className="font-mono text-[10px] uppercase tracking-[0.16em] text-muted-foreground">{c.label}</p>
            <p className="mt-1 text-xl font-bold tabular-nums tracking-tight text-foreground">{statsQuery.isError ? "—" : c.value}</p>
            <p className="mt-0.5 text-[11px] text-muted-foreground">{c.sub}</p>
          </Card>
        ))}
      </div>

      {stats?.index && (
        <div className="mb-4 flex flex-wrap items-center gap-3 rounded-lg border border-border bg-secondary/30 px-3 py-2 text-xs">
          <span className="text-muted-foreground">索引状态</span>
          <span className="text-emerald-600 dark:text-emerald-400">已索引 {stats.index.indexed}</span>
          <span className="text-blue-600 dark:text-blue-400">待处理 {stats.index.pending}</span>
          <span className={stats.index.failed > 0 ? "text-destructive" : "text-muted-foreground"}>失败 {stats.index.failed}</span>
          {(stats.index.failed > 0 || stats.index.pending > 0) && (
            <Button variant="outline" size="sm" className="ml-auto h-7 text-xs" onClick={retryFailedIndex} disabled={reindexing}>
              <RefreshCw className={cn("h-3 w-3", reindexing && "animate-spin")} /> 重试失败/待处理索引
            </Button>
          )}
        </div>
      )}

      <div className="mb-4 flex flex-wrap items-center gap-2">
        <div className="relative min-w-[180px] flex-1 sm:max-w-xs">
          <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
          <Input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="按 URL / 域名 / 标题搜索…" className="h-9 rounded-full pl-9" aria-label="搜索数据" />
        </div>
        <Input value={domain} onChange={(e) => setDomain(e.target.value)} placeholder="域名筛选" className="h-9 w-36 text-xs" aria-label="域名筛选" />
        <select
          aria-label="索引状态筛选"
          value={indexStatus}
          onChange={(e) => setIndexStatus(e.target.value)}
          className="h-9 rounded-lg border border-border bg-card px-2 text-xs text-foreground"
        >
          <option value="">全部索引状态</option>
          <option value="indexed">已索引</option>
          <option value="pending">待索引</option>
          <option value="failed">索引失败</option>
        </select>
        <Input value={taskId} onChange={(e) => setTaskId(e.target.value)} placeholder="任务 ID" className="h-9 w-28 font-mono text-xs" aria-label="任务ID筛选" />
        {(search || domain || indexStatus || taskId) && (
          <Button variant="ghost" size="sm" onClick={() => { setSearch(""); setDomain(""); setIndexStatus(""); setTaskId(""); }}>
            清除筛选
          </Button>
        )}
        <span className="ml-auto font-mono text-[11px] tabular-nums text-muted-foreground">
          {dataQuery.isError ? "数据数量暂不可用" : `共 ${total} 条 · 第 ${page}/${totalPages} 页`}
        </span>
      </div>

      <Card className="overflow-hidden">
        {dataQuery.isLoading ? (
          <div className="space-y-2 p-4">{Array.from({ length: 6 }).map((_, i) => <Skeleton key={i} className="h-12 w-full" />)}</div>
        ) : dataQuery.isError ? (
          <EmptyState
            icon={Database}
            title="数据加载失败"
            description="数据库连接异常，当前无法确认数据数量。恢复连接后重试。"
            action={<Button variant="outline" onClick={() => { dataQuery.refetch(); statsQuery.refetch(); }}>重新加载</Button>}
          />
        ) : rows.length === 0 ? (
          <EmptyState
            icon={Database}
            title="没有数据"
            description={(debouncedSearch || domain || indexStatus || taskId) ? "当前筛选条件下没有数据，试试放宽条件。" : "先用 Agent 或批量爬取采集一些页面。"}
          />
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-border bg-secondary/30 text-left font-mono text-[10px] uppercase tracking-[0.16em] text-muted-foreground">
                  <th className="px-4 py-2.5 font-medium">标题 / URL</th>
                  <th className="hidden px-4 py-2.5 font-medium md:table-cell">域名</th>
                  <th className="hidden px-4 py-2.5 font-medium sm:table-cell">索引</th>
                  <th className="hidden px-4 py-2.5 font-medium lg:table-cell">时间</th>
                  <th className="px-4 py-2.5" />
                </tr>
              </thead>
              <tbody className="divide-y divide-border/60">
                {rows.map((row) => (
                  <tr key={row.id || row.url} className="row-hover-actions transition-colors hover:bg-accent/30">
                    <td className="max-w-[420px] px-4 py-2.5">
                      <p className="truncate font-medium text-foreground">{row.title || "（无标题）"}</p>
                      <a href={row.url} target="_blank" rel="noreferrer" className="block truncate font-mono text-[11px] text-muted-foreground hover:text-brand">{row.url}</a>
                    </td>
                    <td className="hidden px-4 py-2.5 md:table-cell">
                      <span className="rounded-md bg-secondary px-1.5 py-0.5 font-mono text-[11px] text-muted-foreground">{row.domain}</span>
                    </td>
                    <td className="hidden px-4 py-2.5 sm:table-cell">
                      <span className={cn("rounded-full border px-2 py-0.5 text-[10px]", (INDEX_META[row.index_status || "pending"] || INDEX_META.pending)!.cls)}>
                        {(INDEX_META[row.index_status || "pending"] || INDEX_META.pending)!.label}
                      </span>
                    </td>
                    <td className="hidden whitespace-nowrap px-4 py-2.5 text-xs text-muted-foreground lg:table-cell">{row.created_at ? timeAgo(row.created_at) : "—"}</td>
                    <td className="px-4 py-2.5 text-right">
                      <span className="row-actions">
                        <Button variant="outline" size="sm" onClick={() => setSelected(row)}>查看</Button>
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {total > PAGE_SIZE && (
          <div className="flex items-center justify-between border-t border-border px-4 py-2.5 text-xs text-muted-foreground">
            <span>共 {total} 条 · 第 {page}/{totalPages} 页</span>
            <div className="flex gap-1">
              <Button variant="ghost" size="icon" disabled={page <= 1} onClick={() => setPage((p) => p - 1)} aria-label="上一页"><ChevronLeft className="h-4 w-4" /></Button>
              <Button variant="ghost" size="icon" disabled={page >= totalPages} onClick={() => setPage((p) => p + 1)} aria-label="下一页"><ChevronRight className="h-4 w-4" /></Button>
            </div>
          </div>
        )}
      </Card>

      <DetailDialog item={selected} onClose={() => setSelected(null)} />

      <Dialog open={!!exportDialog} onClose={() => setExportDialog(null)} title={`导出 ${exportDialog?.format.toUpperCase() || ""}`}>
        {exportDialog && (
          <div className="space-y-3 text-sm">
            {exportDialog.too_large ? (
              <p role="alert" className="text-destructive">
                当前筛选结果共 {exportDialog.total} 条，超过单次导出上限 {exportDialog.max_rows} 条。请按域名、任务、索引状态或搜索词缩小范围后再导出（不会静默截断）。
              </p>
            ) : (
              <p className="text-muted-foreground">
                将按当前筛选条件导出 <strong className="text-foreground">{exportDialog.total}</strong> 条数据（上限 {exportDialog.max_rows} 条），文件数量与确认数量一致。
              </p>
            )}
            <div className="flex justify-end gap-2">
              <Button variant="outline" size="sm" onClick={() => setExportDialog(null)}>取消</Button>
              {!exportDialog.too_large && (
                <Button size="sm" asChild>
                  <a href={exportHref} download={`nia-data-export.${exportDialog.format}`} onClick={() => setExportDialog(null)}>确认导出 {exportDialog.total} 条</a>
                </Button>
              )}
            </div>
          </div>
        )}
      </Dialog>
    </div>
  );
}

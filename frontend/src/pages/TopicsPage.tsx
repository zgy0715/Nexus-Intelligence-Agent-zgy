/**
 * 主题订阅 — 持续跟踪一个主题的多个来源，检测变化并生成带引用的报告。
 * 闭环：创建主题 →（周期/立即）采集 → 变更检测 → 报告查看/导出。
 */

import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import {
  AlertCircle,
  ChevronDown,
  Clock,
  Download,
  FileText,
  Loader2,
  Play,
  Plus,
  Radar,
  RefreshCw,
  Trash2,
} from "lucide-react";
import ReactMarkdown from "react-markdown";
import { toast } from "sonner";
import { api } from "@/api/client";
import type { Topic, TopicReportDetail, TopicReportSummary } from "@/types";
import { taskStatusMeta } from "@/lib/tasks";
import { cn, timeAgo } from "@/lib/utils";
import { PageHeader } from "@/components/PageHeader";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { Input, Textarea } from "@/components/ui/Input";
import { Skeleton } from "@/components/ui/Skeleton";
import { EmptyState } from "@/components/ui/EmptyState";

const PRESET = {
  name: "AI 产品更新",
  description: "持续跟踪主要 AI 产品官网的公告与更新，汇总变化与要点",
  sources: "https://www.anthropic.com/news\nhttps://openai.com/news",
  keywords: "发布,更新,模型,API,功能",
  interval_minutes: 720,
  max_pages: 12,
  report_template: "重点关注：产品发布、模型更新、API 变更、价格与可用性变化。",
};

function ReportViewer({ topicId, reportId }: { topicId: string; reportId: string }) {
  const [detail, setDetail] = useState<TopicReportDetail | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    let alive = true;
    api.getTopicReport(topicId, reportId)
      .then((d) => { if (alive) setDetail(d); })
      .catch((e) => { if (alive) setError(e instanceof Error ? e.message : String(e)); });
    return () => { alive = false; };
  }, [topicId, reportId]);

  if (error) return <p role="alert" className="p-3 text-sm text-destructive">{error}</p>;
  if (!detail) return <Skeleton className="m-3 h-40" />;
  return (
    <div className="border-t border-border bg-secondary/20 p-4">
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <span className="font-mono text-[11px] text-muted-foreground">{timeAgo(detail.created_at)}</span>
        <a
          href={api.topicReportExportUrl(topicId, reportId, "md")}
          className="inline-flex items-center gap-1 rounded-md border border-border px-2 py-1 text-xs text-muted-foreground hover:text-foreground"
        >
          <Download className="h-3 w-3" /> 导出 Markdown
        </a>
        <a
          href={api.topicReportExportUrl(topicId, reportId, "json")}
          className="inline-flex items-center gap-1 rounded-md border border-border px-2 py-1 text-xs text-muted-foreground hover:text-foreground"
        >
          <Download className="h-3 w-3" /> 导出 JSON
        </a>
        {detail.task_id && (
          <Link to={`/tasks/${detail.task_id}`} className="text-xs text-brand hover:underline">查看采集任务</Link>
        )}
      </div>
      <div className="markdown max-h-[520px] overflow-auto rounded-lg border border-border bg-card p-4 text-sm">
        <ReactMarkdown>{detail.content}</ReactMarkdown>
      </div>
    </div>
  );
}

function TopicCard({ topic, onChanged }: { topic: Topic; onChanged: () => void }) {
  const [reports, setReports] = useState<TopicReportSummary[] | null>(null);
  const [openReport, setOpenReport] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const loadReports = useCallback(async () => {
    try {
      const res = await api.listTopicReports(topic.id);
      setReports(res.reports);
    } catch (e) {
      toast.error("报告加载失败", { description: e instanceof Error ? e.message : String(e) });
    }
  }, [topic.id]);

  const run = async () => {
    if (busy) return;
    setBusy(true);
    try {
      const res = await api.runTopic(topic.id);
      toast.success("已触发主题采集", { description: `任务 ${res.task_id.slice(0, 8)} 完成后会在下方生成报告` });
      setTimeout(() => { void loadReports(); onChanged(); }, 6000);
    } catch (e) {
      toast.error("触发失败", { description: e instanceof Error ? e.message : String(e) });
    } finally {
      setBusy(false);
    }
  };

  const toggle = async () => {
    try {
      await api.updateTopic(topic.id, { enabled: !topic.enabled });
      onChanged();
    } catch (e) {
      toast.error("更新失败", { description: e instanceof Error ? e.message : String(e) });
    }
  };

  const remove = async () => {
    try {
      await api.deleteTopic(topic.id);
      toast.success("主题已删除");
      onChanged();
    } catch (e) {
      toast.error("删除失败", { description: e instanceof Error ? e.message : String(e) });
    }
  };

  const status = taskStatusMeta(topic.last_status || "queued");
  return (
    <Card className="overflow-hidden">
      <div className="flex flex-wrap items-start justify-between gap-3 p-4">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="text-base font-semibold text-foreground">{topic.name}</h2>
            <span className="rounded-full border border-border px-2 py-0.5 text-[10px] text-muted-foreground">
              每 {topic.interval_minutes} 分钟
            </span>
            {topic.last_status && (
              <span className={cn("rounded-full border px-2 py-0.5 text-[10px]", status.className)}>
                上次：{status.label}
              </span>
            )}
            {!topic.enabled && <span className="text-[10px] text-amber-600">已暂停</span>}
          </div>
          {topic.description && <p className="mt-1 text-sm text-muted-foreground">{topic.description}</p>}
          <div className="mt-2 flex flex-wrap gap-1">
            {(topic.keywords || []).map((k) => (
              <span key={k} className="rounded-full bg-secondary px-2 py-0.5 text-[10px] text-muted-foreground">{k}</span>
            ))}
          </div>
          <p className="mt-2 line-clamp-2 break-all font-mono text-[11px] text-muted-foreground">
            来源：{(topic.sources || []).join(" · ")}
          </p>
          <p className="mt-1 text-[11px] text-muted-foreground">
            {topic.last_run_at ? `上次执行 ${timeAgo(topic.last_run_at)}` : "尚未执行"}
            {topic.next_run_at ? ` · 下次计划 ${new Date(topic.next_run_at.endsWith("Z") ? topic.next_run_at : `${topic.next_run_at}Z`).toLocaleString("zh-CN")}` : ""}
          </p>
        </div>
        <div className="flex shrink-0 flex-wrap items-center gap-1.5">
          <Button size="sm" onClick={run} disabled={busy || !topic.enabled}>
            {busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Play className="h-3.5 w-3.5" />} 立即执行
          </Button>
          <Button
            variant="outline"
            size="sm"
            onClick={() => {
              if (reports === null) void loadReports();
              else setReports(null);
              setOpenReport(null);
            }}
          >
            <FileText className="h-3.5 w-3.5" /> 报告
            <ChevronDown className={cn("h-3 w-3 transition-transform", reports !== null && "rotate-180")} />
          </Button>
          <Button variant="ghost" size="sm" onClick={toggle}>{topic.enabled ? "暂停" : "启用"}</Button>
          <Button variant="ghost" size="sm" onClick={remove} title="删除主题"><Trash2 className="h-3.5 w-3.5" /></Button>
        </div>
      </div>

      {reports !== null && (
        <div className="border-t border-border">
          {reports.length === 0 ? (
            <p className="p-4 text-sm text-muted-foreground">还没有报告。点击「立即执行」采集后会生成带来源引用的报告。</p>
          ) : (
            <ul className="divide-y divide-border/60">
              {reports.map((r) => (
                <li key={r.id}>
                  <button
                    type="button"
                    onClick={() => setOpenReport(openReport === r.id ? null : r.id)}
                    className="flex w-full items-center gap-3 px-4 py-2.5 text-left text-sm transition hover:bg-accent/30"
                  >
                    <FileText className="h-4 w-4 shrink-0 text-brand" />
                    <span className="min-w-0 flex-1 truncate text-foreground">{r.title}</span>
                    <span className="hidden text-xs text-muted-foreground sm:inline">
                      {r.stats?.documents ?? 0} 篇 · {r.stats?.changes ?? 0} 处变化
                    </span>
                    <span className="text-xs text-muted-foreground">{timeAgo(r.created_at)}</span>
                  </button>
                  {openReport === r.id && <ReportViewer topicId={topic.id} reportId={r.id} />}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </Card>
  );
}

export default function TopicsPage() {
  const [topics, setTopics] = useState<Topic[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [formOpen, setFormOpen] = useState(false);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [sources, setSources] = useState("");
  const [keywords, setKeywords] = useState("");
  const [interval, setIntervalMinutes] = useState(360);
  const [maxPages, setMaxPages] = useState(12);
  const [reportTemplate, setReportTemplate] = useState("");
  const [submitting, setSubmitting] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const res = await api.listTopics();
      setTopics(res.topics);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void load(); }, [load]);

  const applyPreset = () => {
    setName(PRESET.name);
    setDescription(PRESET.description);
    setSources(PRESET.sources);
    setKeywords(PRESET.keywords);
    setIntervalMinutes(PRESET.interval_minutes);
    setMaxPages(PRESET.max_pages);
    setReportTemplate(PRESET.report_template);
    setFormOpen(true);
  };

  const submit = async () => {
    if (!name.trim()) return toast.error("请填写主题名称");
    const sourceList = sources.split("\n").map((s) => s.trim()).filter(Boolean);
    if (sourceList.length === 0) return toast.error("请至少填写一个来源 URL（网页或 RSS）");
    setSubmitting(true);
    try {
      await api.createTopic({
        name: name.trim(),
        description: description.trim(),
        sources: sourceList,
        keywords: keywords.split(/[,，\n]/).map((k) => k.trim()).filter(Boolean),
        interval_minutes: interval,
        max_pages: maxPages,
        report_template: reportTemplate.trim(),
      });
      toast.success("主题已创建");
      setFormOpen(false);
      setName(""); setDescription(""); setSources(""); setKeywords(""); setReportTemplate("");
      await load();
    } catch (e) {
      toast.error("创建失败", { description: e instanceof Error ? e.message : String(e) });
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="mx-auto max-w-[1100px] p-4 lg:p-8">
      <PageHeader
        icon={Radar}
        eyebrow="情报 · Topics"
        title="主题订阅"
        subtitle="一个主题绑定多个网页/RSS 来源，持续采集并检测变化，生成带引用的情报报告"
        actions={
          <>
            <Button variant="outline" size="sm" onClick={applyPreset}>
              <Radar className="h-3.5 w-3.5" /> AI 产品更新模板
            </Button>
            <Button variant="outline" size="sm" onClick={() => void load()} disabled={loading}>
              <RefreshCw className={cn("h-3.5 w-3.5", loading && "animate-spin")} /> 刷新
            </Button>
            <Button size="sm" onClick={() => setFormOpen((v) => !v)}>
              <Plus className="h-3.5 w-3.5" /> 新建主题
            </Button>
          </>
        }
      />

      {error && (
        <div role="alert" className="mb-4 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-destructive/30 bg-destructive/5 p-3 text-sm text-destructive">
          <span className="flex items-center gap-2"><AlertCircle className="h-4 w-4" /> 主题加载失败：{error}</span>
          <Button variant="outline" size="sm" onClick={() => void load()}>重新加载</Button>
        </div>
      )}

      {formOpen && (
        <Card className="mb-5 space-y-3 p-4">
          <h2 className="text-sm font-semibold text-foreground">新建主题订阅</h2>
          <div className="grid gap-3 md:grid-cols-2">
            <label className="block text-xs text-muted-foreground">
              主题名称
              <Input value={name} onChange={(e) => setName(e.target.value)} placeholder="例如：AI 产品更新" className="mt-1" />
            </label>
            <label className="block text-xs text-muted-foreground">
              关注关键词（逗号分隔）
              <Input value={keywords} onChange={(e) => setKeywords(e.target.value)} placeholder="发布, 更新, 模型" className="mt-1" />
            </label>
            <label className="block text-xs text-muted-foreground md:col-span-2">
              来源 URL（每行一个，支持网页与 RSS/Atom；RSS 会自动展开最新条目）
              <Textarea value={sources} onChange={(e) => setSources(e.target.value)} className="mt-1 min-h-[80px] font-mono text-xs" placeholder={"https://www.anthropic.com/news\nhttps://openai.com/news.xml"} />
            </label>
            <label className="block text-xs text-muted-foreground md:col-span-2">
              主题说明
              <Input value={description} onChange={(e) => setDescription(e.target.value)} className="mt-1" placeholder="这个主题关注什么" />
            </label>
            <label className="block text-xs text-muted-foreground">
              采集周期（分钟）
              <Input type="number" min={5} max={10080} value={interval} onChange={(e) => setIntervalMinutes(Number(e.target.value))} className="mt-1 w-32" />
            </label>
            <label className="block text-xs text-muted-foreground">
              每轮最大页数
              <Input type="number" min={1} max={100} value={maxPages} onChange={(e) => setMaxPages(Number(e.target.value))} className="mt-1 w-32" />
            </label>
            <label className="block text-xs text-muted-foreground md:col-span-2">
              报告模板 / 备注（可选）
              <Textarea value={reportTemplate} onChange={(e) => setReportTemplate(e.target.value)} className="mt-1 min-h-[60px]" placeholder="希望报告重点关注的内容" />
            </label>
          </div>
          <div className="flex justify-end gap-2">
            <Button variant="ghost" size="sm" onClick={() => setFormOpen(false)}>取消</Button>
            <Button size="sm" onClick={submit} loading={submitting} disabled={submitting}>创建主题</Button>
          </div>
        </Card>
      )}

      {loading && topics.length === 0 ? (
        <div className="space-y-3">
          <Skeleton className="h-36 w-full" />
          <Skeleton className="h-36 w-full" />
        </div>
      ) : topics.length === 0 && !error ? (
        <EmptyState
          icon={Radar}
          title="还没有主题订阅"
          description="创建一个主题（例如「AI 产品更新」），绑定官网公告或 RSS，之后每次执行都会保留版本、检测变化并生成带引用的报告"
          action={<Button onClick={applyPreset}><Plus className="h-4 w-4" /> 使用「AI 产品更新」模板</Button>}
        />
      ) : (
        <div className="space-y-3">
          {topics.map((t) => <TopicCard key={t.id} topic={t} onChanged={() => void load()} />)}
        </div>
      )}

      <p className="mt-4 flex items-center justify-center gap-1 text-center text-[11px] text-muted-foreground">
        <Clock className="h-3 w-3" /> 周期调度复用定时采集（全局并发预算共享）；每次执行记录可在
        <Link to="/tasks" className="text-brand hover:underline">任务中心</Link>
        查看。
      </p>
    </div>
  );
}

/**
 * 批量 / 整站爬取 — 指令台 + 全屏接管。
 * 未开始：居中指令台（聚焦光环 + 选项芯片 + 发光 CTA）；
 * 运行中：状态条（流光进度 + 数字滚动）→ 表格式结果流逐行滑入。
 */

import { useEffect, useRef, useState } from "react";
import { AnimatePresence, motion, type Variants } from "motion/react";
import { toast } from "sonner";
import { Globe, Play, Square, Link2, CheckCircle2, XCircle, Loader2 } from "lucide-react";
import { api } from "@/api/client";
import { SSE_RECONNECTING_MESSAGE } from "@/api/errors";
import type { BatchEvent } from "@/types";
import { Card } from "@/components/ui/Card";
import { Button } from "@/components/ui/Button";
import { Input, Textarea } from "@/components/ui/Input";
import { Badge } from "@/components/ui/Badge";
import { EmptyState } from "@/components/ui/EmptyState";
import { PageHeader } from "@/components/PageHeader";
import { TopProgressBar } from "@/components/TopProgressBar";
import { AnimatedNumber } from "@/components/AnimatedNumber";
import { TaskLink } from "@/components/TaskLink";
import { cn } from "@/lib/utils";

interface PageRow {
  url: string;
  title?: string;
  chars?: number;
  ok: boolean;
  error?: string;
  stored?: boolean;
  indexed?: boolean;
}

interface FindingRow {
  url: string;
  title?: string;
  data?: Record<string, unknown>;
}

type Outcome = "completed" | "partial" | "failed" | "cancelled";
interface CrawlStats {
  pages_crawled: number;
  findings: number;
  elapsed: number;
  pages_stored?: number;
  pages_indexed?: number;
}
const OUTCOME_LABEL: Record<Outcome, string> = {
  completed: "爬取完成", partial: "部分完成，请检查提示", failed: "爬取未成功", cancelled: "已取消",
};

function newIdemKey(): string {
  return globalThis.crypto?.randomUUID?.() ?? `${Date.now()}-${Math.random().toString(36).slice(2)}`;
}

const rowVariants: Variants = {
  hidden: { opacity: 0, y: 14 },
  show: (i: number) => ({ opacity: 1, y: 0, transition: { delay: Math.min(i, 8) * 0.05, duration: 0.28, ease: "easeOut" } }),
};

export default function CrawlPage() {
  const [seeds, setSeeds] = useState("");
  const [instruction, setInstruction] = useState("");
  const [maxDepth, setMaxDepth] = useState(0);
  const [maxPages, setMaxPages] = useState(20);
  const [sameDomain, setSameDomain] = useState(true);
  const [useJs, setUseJs] = useState(false);
  const [schemaText, setSchemaText] = useState("");
  const [schemaOpen, setSchemaOpen] = useState(false);
  const idemKeyRef = useRef<string | null>(null);

  const [running, setRunning] = useState(false);
  const [starting, setStarting] = useState(false);
  const startRef = useRef(false);
  const outcomeRef = useRef<Outcome | null>(null);
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  const [error, setError] = useState("");
  const [warnings, setWarnings] = useState<string[]>([]);
  const busy = running || starting;
  const finish = (status: Outcome) => {
    outcomeRef.current = status;
    setOutcome(status);
    setRunning(false);
  };
  const [taskId, setTaskId] = useState<string | null>(null);
  const [pages, setPages] = useState<PageRow[]>([]);
  const [findings, setFindings] = useState<FindingRow[]>([]);
  const [stats, setStats] = useState<CrawlStats | null>(null);
  const cleanupRef = useRef<(() => void) | null>(null);
  // SSE 回调里读 state 会拿到创建时的闭包快照，计数用 ref 兜底
  const pagesCountRef = useRef(0);

  useEffect(() => () => cleanupRef.current?.(), []);

  useEffect(() => {
    pagesCountRef.current = pages.length;
  }, [pages]);

  const handleEvent = (e: BatchEvent) => {
    setError((prev) => prev === SSE_RECONNECTING_MESSAGE ? "" : prev);
    switch (e.event) {
      case "page":
        setPages((p) => [
          ...p,
          { url: String(e.url), title: e.title as string, chars: e.chars as number, ok: true, stored: e.stored as boolean | undefined, indexed: e.indexed as boolean | undefined },
        ]);
        break;
      case "page_error":
        setPages((p) => [...p, { url: String(e.url), ok: false, error: e.error as string }]);
        break;
      case "storage_error":
      case "index_error":
      case "extraction_error":
        setWarnings((prev) => [...new Set([...prev, String(e.error || "部分处理失败，请检查系统设置")])]);
        break;
      case "finding":
        setFindings((f) => [
          ...f,
          { url: String(e.url), title: e.title as string, data: e.data as Record<string, unknown> },
        ]);
        break;
      case "result": {
        const completedPages = e.pages as PageRow[] | undefined;
        if (Array.isArray(completedPages)) {
          setPages((prev) => [...completedPages.map((page) => ({ ...page, ok: true })), ...prev.filter((page) => !page.ok)]);
        }
        const rows = (e.findings as FindingRow[]) || [];
        if (rows.length > 0) {
          setFindings(rows.map((f) => ({ url: f.url, title: f.title, data: f.data })));
        }
        setStats(e.stats as CrawlStats);
        break;
      }
      case "done":
        setStats((prev) => ({
          pages_crawled: (e.pages_crawled as number) ?? prev?.pages_crawled ?? pagesCountRef.current,
          findings: (e.findings as number) ?? prev?.findings ?? 0,
          elapsed: (e.elapsed as number) ?? prev?.elapsed ?? 0,
          pages_stored: e.pages_stored as number | undefined,
          pages_indexed: e.pages_indexed as number | undefined,
        }));
        finish((e.status as Outcome) || ((e.pages_crawled as number) > 0 ? "completed" : "failed"));
        break;
      case "cancelled":
        finish("cancelled");
        toast.info("爬取已取消");
        break;
      case "error":
        finish("failed");
        setError(String(e.error || "爬取失败"));
        toast.error("爬取出错", { description: e.error as string });
        break;
    }
  };

  const handleStart = async () => {
    if (startRef.current || running) return;
    const seedList = seeds
      .split("\n")
      .map((s) => s.trim())
      .filter(Boolean);
    if (seedList.length === 0) return toast.error("请至少填写一个 URL");
    if (!Number.isInteger(maxPages) || maxPages < 1 || maxPages > 500) return toast.error("最大页数需要是 1–500 的整数");
    if (!Number.isInteger(maxDepth) || maxDepth < 0 || maxDepth > 5) return toast.error("跟随深度需要是 0–5 的整数");
    let schema: { name: string; type?: string; required?: boolean; description?: string; example?: string }[] = [];
    if (schemaText.trim()) {
      try {
        const parsed = JSON.parse(schemaText);
        if (!Array.isArray(parsed) || parsed.some((f) => !f || typeof f !== "object" || !String((f as { name?: unknown }).name || "").trim())) {
          throw new Error("Schema 必须是字段数组，每项包含 name");
        }
        schema = parsed;
      } catch (e) {
        return toast.error("字段 Schema 无效", { description: e instanceof Error ? e.message : String(e) });
      }
    }

    cleanupRef.current?.();
    setPages([]);
    setFindings([]);
    setStats(null);
    setError("");
    setWarnings([]);
    outcomeRef.current = null;
    setOutcome(null);
    startRef.current = true;
    setStarting(true);

    try {
      if (!idemKeyRef.current) idemKeyRef.current = newIdemKey();
      const { task_id } = await api.batchCrawl({
        seeds: seedList,
        instruction: instruction.trim(),
        use_js: useJs,
        max_depth: maxDepth,
        max_pages: maxPages,
        same_domain_only: sameDomain,
        schema,
      }, idemKeyRef.current);
      idemKeyRef.current = null;
      setTaskId(task_id);
      setRunning(true);
      cleanupRef.current = api.subscribeBatch(
        task_id,
        handleEvent,
        () => {
          if (outcomeRef.current === "completed") toast.success("爬取完成");
          else if (outcomeRef.current === "partial") toast.warning("部分完成，请检查保存与索引提示");
          else if (!outcomeRef.current) {
            setError("连接已结束，但没有收到最终状态，请重新检查任务");
            finish("failed");
          }
        },
        (err) => {
          setError(err);
          if (err !== SSE_RECONNECTING_MESSAGE) finish("failed");
        },
      );
    } catch (e) {
      setRunning(false);
      setError(e instanceof Error ? e.message : String(e));
      toast.error("启动失败", { description: e instanceof Error ? e.message : String(e) });
    } finally {
      startRef.current = false;
      setStarting(false);
    }
  };

  const handleStop = async () => {
    if (!taskId) return;
    try {
      const res = await api.cancelBatch(taskId);
      toast.info(res.message);
    } catch (e) {
      toast.error("取消失败", { description: e instanceof Error ? e.message : String(e) });
    }
  };

  const started = running || pages.length > 0 || findings.length > 0 || !!stats || !!outcome;

  const optionChip = (active: boolean) =>
    cn(
      "flex cursor-pointer items-center gap-1.5 rounded-lg border px-2.5 py-1.5 text-xs transition-colors",
      active
        ? "border-brand/50 bg-brand/10 text-foreground"
        : "border-border bg-secondary/40 text-muted-foreground hover:text-foreground",
    );

  return (
    <div className="mx-auto max-w-[1100px] p-4 lg:p-8">
      <PageHeader
        icon={Globe}
        eyebrow="采集 · Batch"
        title="批量 / 整站爬取"
        subtitle="并发抓取多个 URL 或按深度跟随链接，可选 AI 结构化提取"
      />

      {error && <p role="alert" className="mb-4 rounded-lg border border-destructive/30 p-3 text-sm text-destructive">{error}</p>}
      {warnings.length > 0 && <div role="status" className="mb-4 rounded-lg border border-amber-500/30 p-3 text-sm text-amber-700 dark:text-amber-400">
        {warnings.map((warning) => <p key={warning}>{warning}</p>)}
      </div>}
      {/* 指令台 */}
      <AnimatePresence initial={false}>
        {!started && (
          <motion.div
            key="deck"
            initial={{ opacity: 0, y: 16, scale: 0.98 }}
            animate={{ opacity: 1, y: 0, scale: 1 }}
            exit={{ opacity: 0, y: -12, scale: 0.98 }}
            transition={{ duration: 0.3, ease: "easeOut" }}
            className="mx-auto max-w-2xl"
          >
            <Card className="composer-focus relative overflow-hidden p-6 transition-all duration-300">
              <div className="grid-bg pointer-events-none absolute inset-0 opacity-30" />
              <div className="relative">
                <label className="mb-2 flex items-center gap-1.5 font-mono text-[11px] uppercase tracking-[0.18em] text-muted-foreground">
                  <Link2 className="h-3.5 w-3.5 text-brand" /> 起始 URL · 每行一个
                </label>
                <Textarea
                  value={seeds}
                  onChange={(e) => setSeeds(e.target.value)}
                  placeholder={"https://www.anthropic.com\nhttps://www.anthropic.com/news"}
                  className="min-h-[96px] border-0 bg-transparent px-0 font-mono text-xs focus-visible:ring-0"
                  disabled={busy}
                />
                <div className="mt-4 rounded-xl border border-border bg-secondary/30 p-4">
                  <label className="mb-2 block text-xs font-medium text-muted-foreground">
                    提取指令（可选，填写则对每页做 AI 结构化提取）
                  </label>
                  <Input
                    value={instruction}
                    onChange={(e) => setInstruction(e.target.value)}
                    placeholder="留空只抓正文，如：标题、日期、要点"
                    className="h-9 border-border/60 bg-card/60"
                    disabled={busy}
                  />
                  <div className="mt-4 flex flex-wrap items-center gap-2.5">
                    <label className="flex items-center gap-1.5 rounded-lg border border-border bg-secondary/40 px-2.5 py-1.5 text-xs text-muted-foreground">
                      深度
                      <Input type="number" min={0} max={5} value={maxDepth} onChange={(e) => setMaxDepth(Number(e.target.value))} className="h-6 w-14 border-0 bg-transparent px-1 text-center font-mono focus-visible:ring-0" disabled={busy} />
                    </label>
                    <label className="flex items-center gap-1.5 rounded-lg border border-border bg-secondary/40 px-2.5 py-1.5 text-xs text-muted-foreground">
                      页数
                      <Input type="number" min={1} max={500} value={maxPages} onChange={(e) => setMaxPages(Number(e.target.value))} className="h-6 w-14 border-0 bg-transparent px-1 text-center font-mono focus-visible:ring-0" disabled={busy} />
                    </label>
                    <button type="button" role="switch" aria-checked={sameDomain} disabled={busy} onClick={() => setSameDomain((v) => !v)} className={optionChip(sameDomain)}>
                      仅同域
                    </button>
                    <button type="button" role="switch" aria-checked={useJs} disabled={busy} onClick={() => setUseJs((v) => !v)} className={optionChip(useJs)}>
                      JS 渲染
                    </button>
                    <button type="button" aria-expanded={schemaOpen} disabled={busy} onClick={() => setSchemaOpen((v) => !v)} className={optionChip(schemaOpen || !!schemaText.trim())}>
                      字段 Schema{schemaText.trim() ? " ✓" : ""}
                    </button>
                  </div>
                  {schemaOpen && (
                    <div className="mt-3 rounded-lg border border-border bg-card/50 p-2.5">
                      <p className="mb-1.5 text-[11px] text-muted-foreground">
                        可选：JSON 字段数组，每项 {"{name, type, required, description, example}"}；填写后提取会做类型校验并保存字段级证据
                      </p>
                      <Textarea
                        value={schemaText}
                        onChange={(e) => setSchemaText(e.target.value)}
                        placeholder={'[{"name":"title","type":"string","required":true,"description":"标题"}]'}
                        className="min-h-[72px] font-mono text-[11px]"
                        disabled={busy}
                        aria-label="字段Schema JSON"
                      />
                    </div>
                  )}
                </div>
                <Button
                  size="lg"
                  className="glow-cta mt-6 h-12 w-full text-base"
                  onClick={handleStart}
                  loading={busy}
                  disabled={busy || !seeds.trim()}
                >
                  <Play className="h-4 w-4" /> 开始爬取
                </Button>
              </div>
            </Card>
          </motion.div>
        )}
      </AnimatePresence>

      {/* 运行 / 结果视图 */}
      <AnimatePresence>
        {started && (
          <motion.div
            key="runtime"
            initial={{ opacity: 0, y: 16 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.3, ease: "easeOut" }}
            className="space-y-4"
          >
            <Card className="overflow-hidden">
              <TopProgressBar running={running} done={outcome === "completed"} />
              <div className="flex flex-wrap items-center gap-x-6 gap-y-2 px-5 py-3.5">
                {running ? (
                  <span className="flex items-center gap-2 text-sm text-foreground">
                    <Loader2 className="h-4 w-4 animate-spin text-brand" /> 爬取中…
                  </span>
                ) : (
                  <span className="flex items-center gap-2 text-sm font-medium text-foreground">
                    {outcome === "completed" ? <CheckCircle2 className="h-4 w-4 text-success" /> : <XCircle className="h-4 w-4 text-amber-600" />} {outcome ? OUTCOME_LABEL[outcome] : "已结束"}
                  </span>
                )}
                <span className="text-sm text-muted-foreground">
                  已抓 <AnimatedNumber value={stats?.pages_crawled ?? pages.filter((p) => p.ok).length} className="font-semibold tabular-nums text-foreground" /> 页
                </span>
                <span className="text-sm text-muted-foreground">
                  发现 <AnimatedNumber value={findings.length} className="font-semibold tabular-nums text-foreground" /> 条
                </span>
                {stats?.pages_stored !== undefined && <span className="text-sm text-muted-foreground">已保存 {stats.pages_stored} 页 · 已索引 {stats.pages_indexed ?? 0} 页</span>}
                {stats && (
                  <span className="text-sm text-muted-foreground">
                    耗时 <span className="font-semibold tabular-nums text-foreground">{stats.elapsed}s</span>
                  </span>
                )}
                <div className="ml-auto flex items-center gap-2">
                  {taskId && (
                    <TaskLink
                      id={taskId}
                      className="text-xs font-medium text-brand underline-offset-2 hover:underline"
                    >
                      任务详情
                    </TaskLink>
                  )}
                  {running && (
                    <Button variant="outline" size="sm" onClick={handleStop}>
                      <Square className="h-3.5 w-3.5" /> 停止
                    </Button>
                  )}
                  {!running && (
                    <Button variant="outline" size="sm" onClick={() => { cleanupRef.current?.(); setPages([]); setFindings([]); setStats(null); setOutcome(null); outcomeRef.current = null; setError(""); setWarnings([]); }}>
                      新任务
                    </Button>
                  )}
                </div>
              </div>
            </Card>

            <Card className="min-h-[420px] overflow-hidden">
              {pages.length === 0 && findings.length === 0 ? (
                <EmptyState icon={Globe} title={running ? "正在启动…" : "尚无结果"} description={running ? "正在抓取第一个页面" : "在指令台填写 URL 并开始爬取"} />
              ) : (
                <div className="max-h-[600px] overflow-auto">
                  {/* 表格式结果流 */}
                  <div className="divide-y divide-border/60">
                    {pages.map((p, i) => (
                      <motion.div
                        key={`p-${p.url}-${i}`}
                        variants={rowVariants}
                        initial="hidden"
                        animate="show"
                        custom={i}
                        className="flex items-center gap-3 px-4 py-2.5 transition-colors hover:bg-accent/30"
                      >
                        {p.ok ? (
                          <CheckCircle2 className="h-4 w-4 shrink-0 text-success" />
                        ) : (
                          <XCircle className="h-4 w-4 shrink-0 text-destructive" />
                        )}
                        <div className="min-w-0 flex-1">
                          <p className="truncate text-[13px] font-medium text-foreground">{p.title || p.url}</p>
                          <p className="truncate font-mono text-[11px] text-muted-foreground">{p.url}</p>
                          {p.stored === false && <p className="text-xs text-destructive">抓取成功，但未保存</p>}
                          {p.stored && p.indexed === false && <p className="text-xs text-amber-600">正文已保存，检索索引未就绪</p>}
                          {p.error && <p className="truncate text-[11px] text-destructive">{p.error}</p>}
                        </div>
                        {p.ok && p.chars != null && (
                          <Badge variant="outline" className="shrink-0 font-mono">{(p.chars / 1000).toFixed(1)}k</Badge>
                        )}
                      </motion.div>
                    ))}
                  </div>
                  {findings.length > 0 && (
                    <div className="space-y-2 border-t border-border bg-secondary/20 p-3">
                      <p className="px-1 font-mono text-[11px] uppercase tracking-[0.18em] text-muted-foreground">
                        结构化提取 · {findings.length}
                      </p>
                      {findings.map((f, i) => (
                        <motion.div
                          key={`f-${f.url}-${i}`}
                          variants={rowVariants}
                          initial="hidden"
                          animate="show"
                          custom={i}
                          className="rounded-lg border border-success/20 bg-card p-3"
                        >
                          <div className="mb-1 text-sm font-medium text-foreground">{f.title || f.url}</div>
                          <a href={f.url} target="_blank" rel="noreferrer" className="line-clamp-1 font-mono text-xs text-brand hover:underline">{f.url}</a>
                          {f.data && (
                            <pre className="mt-1.5 max-h-40 overflow-auto rounded bg-secondary p-2 font-mono text-[11px] text-muted-foreground">
                              {JSON.stringify(f.data, null, 2)}
                            </pre>
                          )}
                        </motion.div>
                      ))}
                    </div>
                  )}
                </div>
              )}
            </Card>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}

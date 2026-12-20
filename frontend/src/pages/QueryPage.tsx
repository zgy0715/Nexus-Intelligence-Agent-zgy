/**
 * 语义问答 — 会话隔离 + 仅知识库模式 + 段落级来源引用高亮。
 */

import { useEffect, useMemo, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  BookOpen,
  Copy,
  ExternalLink,
  MessageSquare,
  Plus,
  RotateCcw,
  Send,
  Square,
  Trash2,
  Zap,
} from "lucide-react";
import ReactMarkdown from "react-markdown";
import { toast } from "sonner";
import { api } from "@/api/client";
import type { ChatMessage, Source } from "@/types";
import {
  mergeChatMessages,
  useChatSession,
  type RetrievalDebug,
  type SessionMessage,
} from "@/features/query/useChatSession";
import { Dialog } from "@/components/Dialog";
import { Button } from "@/components/ui/Button";
import { Input } from "@/components/ui/Input";
import { Skeleton } from "@/components/ui/Skeleton";
import { cn, timeAgo } from "@/lib/utils";

const EXAMPLE_QUESTIONS = [
  "这些网站主要讲了什么？",
  "总结一下最近爬取的内容要点",
  "有哪些和 AI 相关的信息？",
];

function newSessionId(): string {
  return globalThis.crypto?.randomUUID?.() ?? `s-${Date.now()}-${Math.random().toString(36).slice(2)}`;
}

function SourceList({ sources, onOpen }: { sources: Source[]; onOpen: (s: Source) => void }) {
  if (!sources || sources.length === 0) return null;
  return (
    <div className="mt-3 flex flex-wrap items-center gap-1.5">
      <span className="flex items-center gap-1 font-mono text-[10px] uppercase tracking-wide text-muted-foreground">
        <Zap className="h-3 w-3 text-brand" /> 来源
      </span>
      {sources.map((s, i) => (
        <span
          key={`${s.crawled_data_id || s.url}-${s.chunk_index ?? i}`}
          className="inline-flex max-w-full items-center gap-1 rounded-full border border-border bg-secondary/60 pl-2 text-[11px] text-muted-foreground"
        >
          <button
            type="button"
            onClick={() => onOpen(s)}
            title={`${s.content_snippet || s.title || s.url}${s.score != null ? ` · 检索分数 ${(s.score * 100).toFixed(0)}%` : ""}`}
            className="max-w-[220px] truncate py-0.5 text-left transition hover:text-foreground"
          >
            [{i + 1}] {s.title || s.url}
            {s.chunk_index != null && s.chunk_index > 0 && (
              <span className="ml-1 font-mono text-[9px] text-muted-foreground/80">段{s.chunk_index + 1}</span>
            )}
          </button>
          <a href={s.url} target="_blank" rel="noreferrer" title="打开原网页" className="pr-2 hover:text-foreground">
            <ExternalLink className="h-2.5 w-2.5" />
          </a>
        </span>
      ))}
    </div>
  );
}

function ModelChain({ models }: { models: { answer?: string } | null }) {
  if (!models?.answer) return null;
  return (
    <span className="rounded-full border border-border bg-secondary/60 px-1.5 py-px font-mono text-[10px] text-muted-foreground">
      {models.answer}
    </span>
  );
}

function RetrievalPipeline({ data }: { data: RetrievalDebug }) {
  const num = (v: unknown) => (typeof v === "number" ? v : undefined);
  const rewrite = num(data.debug.rewrite);
  const vectorHits = num(data.debug.vector_hits);
  const bm25Hits = num(data.debug.bm25_hits);
  const rerankApplied = data.debug.rerank === true || (typeof data.debug.rerank === "number" && data.debug.rerank > 0);
  const steps: Array<{ label: string; value?: string; tone?: "brand" }> = [];
  if (rewrite != null && rewrite > 0) steps.push({ label: "查询改写", value: `+${rewrite}` });
  if (vectorHits != null) steps.push({ label: "向量召回", value: `${vectorHits}` });
  if (bm25Hits != null) steps.push({ label: "BM25 召回", value: `${bm25Hits}` });
  steps.push({ label: "RRF 融合" });
  if (rerankApplied) steps.push({ label: "重排", value: "开" });
  steps.push({ label: "来源", value: `${data.count}`, tone: "brand" });
  return (
    <div className="mt-2 flex flex-wrap items-center gap-x-1 gap-y-1 font-mono text-[10px]">
      {steps.map((s, i) => (
        <span key={s.label} className="flex items-center gap-1">
          {i > 0 && <span className="text-border">→</span>}
          <span
            className={cn(
              "rounded-full border px-1.5 py-px",
              s.tone === "brand"
                ? "border-brand/30 bg-brand/10 text-brand"
                : "border-border bg-secondary/50 text-muted-foreground",
            )}
          >
            {s.label}
            {s.value && <span className="ml-0.5 text-foreground/80">{s.value}</span>}
          </span>
        </span>
      ))}
      <span
        title="检索相似度分数，仅表示召回匹配程度，不等同于答案正确概率"
        className="ml-1 rounded-full border border-border bg-secondary/50 px-1.5 py-px text-muted-foreground"
      >
        检索分数 <span className="text-foreground/80">{(data.relevance * 100).toFixed(0)}%</span>
      </span>
    </div>
  );
}

function ModeBadge({ mode }: { mode?: SessionMessage["mode"] }) {
  if (!mode) return null;
  if (mode === "rag") {
    return (
      <span className="rounded-full border border-emerald-500/30 bg-emerald-500/10 px-1.5 py-px text-[10px] text-emerald-600 dark:text-emerald-400">
        基于知识库（含来源）
      </span>
    );
  }
  if (mode === "insufficient") {
    return (
      <span className="rounded-full border border-amber-500/30 bg-amber-500/10 px-1.5 py-px text-[10px] text-amber-600 dark:text-amber-400">
        知识库证据不足
      </span>
    );
  }
  if (mode === "chat") {
    return (
      <span className="rounded-full border border-border bg-secondary/50 px-1.5 py-px text-[10px] text-muted-foreground">
        普通聊天（无知识库来源）
      </span>
    );
  }
  return null;
}

function MessageBlock({
  msg,
  streaming,
  models,
  retrieval,
  onRegenerate,
  onOpenSource,
}: {
  msg: SessionMessage;
  streaming?: boolean;
  models?: { answer?: string } | null;
  retrieval?: RetrievalDebug | null;
  onRegenerate?: () => void;
  onOpenSource: (s: Source) => void;
}) {
  const isUser = msg.role === "user";
  if (isUser) {
    return (
      <div className="flex justify-end">
        <div className="max-w-[85%] rounded-2xl rounded-br-md bg-secondary px-4 py-2.5 text-sm leading-relaxed text-foreground">
          <p className="whitespace-pre-wrap">{msg.content}</p>
        </div>
      </div>
    );
  }
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(msg.content);
      toast.success("回答已复制");
    } catch {
      toast.error("复制失败：剪贴板不可用");
    }
  };
  return (
    <div className="group">
      <div className="markdown text-sm leading-relaxed">
        {msg.content ? <ReactMarkdown>{msg.content}</ReactMarkdown> : streaming ? "检索与生成中…" : null}
        {streaming && <span className="mr-0.5 inline-block h-4 w-2 animate-pulse bg-brand/70 align-middle" />}
      </div>
      {msg.error && <p role="alert" className="mt-2 text-sm text-destructive">{msg.error}</p>}
      {msg.notice && <p role="status" className="mt-2 text-xs text-amber-600">{msg.notice}</p>}
      {msg.mode === "chat" && (
        <p className="mt-2 text-xs text-amber-600">
          未检索到知识库来源，此回答为模型的一般回答，请自行核实；可开启「仅基于知识库」避免无依据回答。
        </p>
      )}
      {retrieval && <RetrievalPipeline data={retrieval} />}
      {msg.sources && msg.sources.length > 0 && <SourceList sources={msg.sources} onOpen={onOpenSource} />}
      <div className="mt-2 flex flex-wrap items-center gap-2">
        {!streaming && <ModelChain models={models ?? null} />}
        {!streaming && <ModeBadge mode={msg.mode} />}
        {!streaming && (msg.created_at || msg.timestamp) && (
          <span className="text-[10px] text-muted-foreground/70">{timeAgo(msg.created_at || msg.timestamp)}</span>
        )}
        {!streaming && msg.content && (
          <button onClick={copy} className="flex items-center gap-1 text-[11px] text-muted-foreground transition hover:text-foreground">
            <Copy className="h-3 w-3" /> 复制回答
          </button>
        )}
        {!streaming && onRegenerate && (
          <button
            onClick={onRegenerate}
            className="flex items-center gap-1 text-[11px] text-muted-foreground transition hover:text-foreground"
          >
            <RotateCcw className="h-3 w-3" /> 重新生成
          </button>
        )}
      </div>
    </div>
  );
}

function SourceDialog({ source, onClose }: { source: Source | null; onClose: () => void }) {
  const detailQuery = useQuery({
    queryKey: ["source-detail", source?.crawled_data_id],
    queryFn: () => api.getDataItem(source!.crawled_data_id!),
    enabled: !!source?.crawled_data_id,
  });
  const doc = detailQuery.data;
  const snippet = (source?.content_snippet || source?.snippet || "").trim();
  const content = doc?.content || "";
  const idx = snippet ? content.indexOf(snippet.slice(0, Math.min(60, snippet.length))) : -1;
  const before = idx >= 0 ? content.slice(0, idx) : content.slice(0, 600);
  const hit = idx >= 0 ? content.slice(idx, idx + snippet.length) : (snippet || content.slice(600, 900));
  const after = idx >= 0 ? content.slice(idx + snippet.length) : content.slice(900);
  return (
    <Dialog open={!!source} onClose={onClose} title={source?.title || source?.url || "来源原文"}>
      <div className="space-y-3 text-sm">
        <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
          <span>段落 #{((source?.chunk_index ?? 0) + 1)}</span>
          {source?.score != null && <span>检索分数 {(source.score * 100).toFixed(0)}%</span>}
          <a href={source?.url} target="_blank" rel="noreferrer" className="text-brand hover:underline">
            打开原网页
          </a>
        </div>
        {detailQuery.isLoading && <Skeleton className="h-32 w-full" />}
        {detailQuery.isError && <p className="text-destructive">无法加载原文，仅显示引用片段：</p>}
        {detailQuery.isLoading ? null : idx >= 0 ? (
          <div className="max-h-[50vh] overflow-auto whitespace-pre-wrap rounded-lg border border-border bg-secondary/30 p-3 text-xs leading-relaxed text-foreground/85">
            {before}
            <mark className="rounded bg-amber-300/70 px-0.5 text-foreground dark:bg-amber-500/40">{hit}</mark>
            {after}
          </div>
        ) : (
          <div className="max-h-[50vh] space-y-2 overflow-auto">
            <div className="rounded-lg border border-amber-500/30 bg-amber-500/10 p-2 text-xs">
              <p className="mb-1 font-medium text-amber-700 dark:text-amber-400">引用片段（问答实际使用的证据）</p>
              <p className="whitespace-pre-wrap">{hit || "（无片段）"}</p>
            </div>
            <div className="whitespace-pre-wrap rounded-lg border border-border bg-secondary/30 p-3 text-xs text-muted-foreground">
              {content.slice(0, 2000) || "（无正文）"}
            </div>
          </div>
        )}
      </div>
    </Dialog>
  );
}

export default function QueryPage() {
  const [input, setInput] = useState("");
  const [clearOpen, setClearOpen] = useState(false);
  const [clearing, setClearing] = useState(false);
  const [knowledgeOnly, setKnowledgeOnly] = useState(false);
  const [sessionId, setSessionId] = useState<string>(() => newSessionId());
  const [sourceView, setSourceView] = useState<Source | null>(null);
  const bottomRef = useRef<HTMLDivElement>(null);
  const queryClient = useQueryClient();
  const session = useChatSession(
    () => {
      queryClient.invalidateQueries({ queryKey: ["chat-history"] });
      queryClient.invalidateQueries({ queryKey: ["chat-sessions"] });
    },
    { sessionId, knowledgeOnly },
  );
  const { streaming } = session;

  const sessionsQuery = useQuery({
    queryKey: ["chat-sessions"],
    queryFn: () => api.getQuerySessions(),
  });
  const historyQuery = useQuery({
    queryKey: ["chat-history", sessionId],
    queryFn: () => api.getQueryHistory(50, sessionId),
  });
  const history = useMemo<ChatMessage[]>(() => historyQuery.data?.history ?? [], [historyQuery.data]);

  const decoratedHistory: ChatMessage[] = useMemo(() => {
    let currentQuestion = "";
    return history.map((m) => {
      const base: ChatMessage = { ...m, id: m.id ?? `history-${m.role}-${m.created_at ?? m.timestamp}-${m.content}` };
      if (base.role === "user") {
        currentQuestion = base.content;
        return base;
      }
      return { ...base, question: base.question ?? currentQuestion };
    });
  }, [history]);

  const messages = mergeChatMessages(decoratedHistory, session.messages);
  const lastContent = session.messages.at(-1)?.content;
  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages.length, lastContent]);

  const doSend = (text?: string) => {
    if (session.send(text ?? input)) setInput("");
  };

  const startNewSession = () => {
    if (streaming) return;
    session.clear();
    setSessionId(newSessionId());
  };

  const switchSession = (id: string) => {
    if (streaming || id === sessionId) return;
    session.clear();
    setSessionId(id);
  };

  const handleClear = async () => {
    setClearing(true);
    try {
      await api.clearChatHistory(sessionId);
      session.clear();
      setClearOpen(false);
      queryClient.invalidateQueries({ queryKey: ["chat-history"] });
      queryClient.invalidateQueries({ queryKey: ["chat-sessions"] });
      toast.success("当前会话已清空");
    } catch {
      toast.error("清空失败，聊天记录已保留");
    } finally {
      setClearing(false);
    }
  };

  const showExamples = messages.length === 0;
  const sessions = sessionsQuery.data?.sessions ?? [];

  return (
    <div className="flex h-full flex-col">
      <div className="shrink-0 border-b border-border/60">
        <div className="mx-auto flex max-w-3xl flex-wrap items-center gap-2 px-4 py-2.5">
          <MessageSquare className="h-4 w-4 text-brand" />
          <h1 className="text-sm font-semibold text-foreground">语义问答</h1>
          <span className="hidden text-xs text-muted-foreground md:inline">
            当前项目内检索 · 会话隔离
          </span>
          <div className="ml-auto flex flex-wrap items-center gap-1.5">
            <select
              aria-label="切换会话"
              value={sessionId}
              onChange={(e) => switchSession(e.target.value)}
              disabled={streaming}
              className="h-8 max-w-[160px] rounded-lg border border-border bg-card px-2 text-xs text-foreground"
            >
              <option value={sessionId}>当前会话</option>
              {sessions.filter((s) => s.session_id !== sessionId).map((s) => (
                <option key={s.session_id} value={s.session_id}>
                  {(s.title || "未命名会话").slice(0, 20)}
                </option>
              ))}
            </select>
            <Button variant="outline" size="sm" onClick={startNewSession} disabled={streaming} title="开启独立会话">
              <Plus className="h-3.5 w-3.5" /> 新会话
            </Button>
            {messages.length > 0 && (
              <Button variant="ghost" size="sm" onClick={() => setClearOpen(true)} disabled={streaming}>
                <Trash2 className="h-3.5 w-3.5" /> 清空
              </Button>
            )}
          </div>
        </div>
      </div>

      {historyQuery.isError && (
        <div role="alert" className="mx-auto w-full max-w-3xl px-4 pt-3 text-sm text-destructive">
          聊天历史加载失败，当前会话仍可继续。
          <button className="ml-2 underline" onClick={() => historyQuery.refetch()}>重试</button>
        </div>
      )}
      <div className="flex-1 overflow-y-auto">
        <div className="mx-auto max-w-3xl space-y-6 px-4 py-6">
          {historyQuery.isLoading ? (
            <div className="space-y-4">
              <Skeleton className="ml-auto h-10 w-2/3" />
              <Skeleton className="h-24 w-full" />
              <Skeleton className="ml-auto h-10 w-1/2" />
            </div>
          ) : showExamples && !streaming ? (
            <div className="flex flex-col items-center justify-center gap-5 py-20 text-center">
              <div className="brand-mark flex h-12 w-12 items-center justify-center rounded-2xl">
                <MessageSquare className="h-6 w-6 text-brand-foreground" />
              </div>
              <div>
                <h2 className="text-lg font-semibold text-foreground">基于当前项目的采集内容提问</h2>
                <p className="mt-1 text-sm text-muted-foreground">BM25 + 向量混合检索，回答附段落级来源引用</p>
              </div>
              <div className="flex flex-wrap justify-center gap-2">
                {EXAMPLE_QUESTIONS.map((q) => (
                  <button
                    key={q}
                    onClick={() => doSend(q)}
                    className="rounded-full border border-border bg-card px-3 py-1.5 text-xs text-muted-foreground transition-colors hover:border-brand/40 hover:text-foreground"
                  >
                    {q}
                  </button>
                ))}
              </div>
            </div>
          ) : (
            <>
              {messages.map((msg, i) => {
                const isLastAssistant = msg.role === "assistant" && i === messages.length - 1;
                const regenerateQuestion = isLastAssistant ? msg.question : undefined;
                return (
                  <MessageBlock
                    key={msg.id}
                    msg={msg}
                    retrieval={msg.retrieval}
                    models={msg.models}
                    streaming={isLastAssistant && streaming}
                    onRegenerate={!streaming && regenerateQuestion ? () => doSend(regenerateQuestion) : undefined}
                    onOpenSource={setSourceView}
                  />
                );
              })}
            </>
          )}
          <div ref={bottomRef} />
        </div>
      </div>

      <div className="shrink-0 bg-gradient-to-t from-background via-background to-transparent px-4 pb-5 pt-2">
        <div className="mx-auto max-w-3xl">
          <div className="mb-2 flex flex-wrap items-center gap-2">
            <button
              type="button"
              role="switch"
              aria-checked={knowledgeOnly}
              onClick={() => setKnowledgeOnly((v) => !v)}
              className={cn(
                "flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs transition-colors",
                knowledgeOnly
                  ? "border-brand/50 bg-brand/10 text-foreground"
                  : "border-border bg-card text-muted-foreground hover:text-foreground",
              )}
            >
              <BookOpen className="h-3.5 w-3.5" />
              仅基于知识库（无证据时明确说明，不自由发挥）
            </button>
            {knowledgeOnly && <span className="text-[11px] text-muted-foreground">开启后未命中来源将返回证据不足</span>}
          </div>
          <div className="composer-focus flex items-center gap-2 rounded-2xl border border-border bg-card p-2 shadow-lg transition-all">
            <Input
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  doSend();
                }
              }}
              placeholder={streaming ? "正在生成回答…" : "输入你的问题，Enter 发送…"}
              className="h-10 border-0 bg-transparent focus-visible:ring-0"
              disabled={streaming}
            />
            {streaming ? (
              <Button size="icon" variant="destructive" className="h-10 w-10 shrink-0 rounded-xl" onClick={session.stop} aria-label="停止生成">
                <Square size={15} />
              </Button>
            ) : (
              <Button size="icon" className={cn("h-10 w-10 shrink-0 rounded-xl", input.trim() && "glow-cta")} onClick={() => doSend()} disabled={!input.trim()} aria-label="发送">
                <Send size={15} />
              </Button>
            )}
          </div>
        </div>
      </div>
      <Dialog open={clearOpen} onClose={() => { if (!clearing) setClearOpen(false); }} title="清空当前会话">
        <p className="text-sm text-muted-foreground">只会删除当前会话的聊天记录，其它会话与项目不受影响。</p>
        <div className="mt-4 flex justify-end gap-2">
          <Button variant="outline" disabled={clearing} onClick={() => setClearOpen(false)}>保留记录</Button>
          <Button variant="destructive" loading={clearing} onClick={handleClear}>确认清空</Button>
        </div>
      </Dialog>
      <SourceDialog source={sourceView} onClose={() => setSourceView(null)} />
    </div>
  );
}

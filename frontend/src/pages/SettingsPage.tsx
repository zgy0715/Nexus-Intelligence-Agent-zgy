/**
 * 系统设置页面（v3.1）— 模型角色可视化 + 服务状态 + 配置分组。
 *
 * - 服务状态四卡：Redis / MySQL / 主力模型 / 辅助模型（TanStack Query 60s 刷新）
 * - 模型角色区：主力（推理/工具/报告）与辅助（摘要/查询改写）各自成卡，
 *   把「模型区别开」落到设置页
 * - 配置按分组展示（模型/Embedding/向量/基础设施/爬取与 Agent/RAG 参数）
 */

import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { CheckCircle2, AlertCircle, Wifi, Rocket } from "lucide-react";
import { toast } from "sonner";
import type { DiagnoseResult } from "@/types";
import { Input } from "@/components/ui/Input";
import {
  Settings,
  RefreshCw,
  Cloud,
  Server,
  Brain,
  Database,
  Boxes,
  SlidersHorizontal,
  Globe,
} from "lucide-react";
import { api } from "@/api/client";
import { PageHeader } from "@/components/PageHeader";
import { Card } from "@/components/ui/Card";
import { Button } from "@/components/ui/Button";
import { Skeleton } from "@/components/ui/Skeleton";
import { cn } from "@/lib/utils";

function SetupGuide() {
  const setupQuery = useQuery({ queryKey: ["setup-checklist"], queryFn: api.getSetupChecklist, retry: false });
  const data = setupQuery.data;
  return (
    <Card className="mb-5 p-4">
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <Rocket className="h-4 w-4 text-brand" />
        <h2 className="text-sm font-semibold text-foreground">首次配置引导</h2>
        {data && (
          <span className={cn(
            "rounded-full border px-2 py-0.5 text-[10px]",
            data.ready ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-600 dark:text-emerald-400" : "border-amber-500/30 bg-amber-500/10 text-amber-600 dark:text-amber-400",
          )}>
            {data.ready ? "核心依赖就绪，可开始采集与问答" : "仍有未就绪项，请按提示处理"}
          </span>
        )}
        {data && <span className="ml-auto font-mono text-[10px] text-muted-foreground">{data.mode} · v{data.version}</span>}
      </div>
      {setupQuery.isLoading ? <Skeleton className="h-28 w-full" /> : setupQuery.isError ? (
        <p role="alert" className="text-sm text-destructive">配置检查加载失败，请确认后端服务可用。</p>
      ) : (
        <ul className="grid gap-2 md:grid-cols-2">
          {(data?.items || []).map((item) => (
            <li key={item.key} className="flex items-start gap-2 rounded-lg border border-border bg-secondary/20 p-2.5 text-xs">
              {item.ok ? <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-500" /> : <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-amber-600" />}
              <div className="min-w-0">
                <p className="font-medium text-foreground">{item.label}</p>
                <p className="mt-0.5 break-words text-muted-foreground">{item.detail}</p>
                {!item.ok && item.hint && <p className="mt-0.5 text-amber-600 dark:text-amber-400">{item.hint}</p>}
              </div>
            </li>
          ))}
        </ul>
      )}
      <div className="mt-3 flex justify-end">
        <Button variant="outline" size="sm" onClick={() => setupQuery.refetch()}>
          <RefreshCw className={cn("h-3.5 w-3.5", setupQuery.isFetching && "animate-spin")} /> 重新检查
        </Button>
      </div>
    </Card>
  );
}

function DiagnoseCard() {
  const [url, setUrl] = useState("https://example.com");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<DiagnoseResult | null>(null);
  const [error, setError] = useState("");
  const run = async () => {
    if (!url.trim() || busy) return;
    setBusy(true); setError(""); setResult(null);
    try {
      const res = await api.networkDiagnose(url.trim());
      setResult(res);
      if (res.ok) toast.success("网络链路正常");
      else toast.error("网络诊断发现问题", { description: res.suggestion });
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Card className="mb-5 p-4">
      <div className="mb-2 flex items-center gap-2">
        <Wifi className="h-4 w-4 text-brand" />
        <h2 className="text-sm font-semibold text-foreground">网络诊断</h2>
        <span className="text-xs text-muted-foreground">按层检查 URL 安全校验 / DNS / TCP / TLS / HTTP / 代理</span>
      </div>
      <div className="flex gap-2">
        <Input value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://example.com" aria-label="诊断目标URL" className="h-9 font-mono text-xs" />
        <Button size="sm" onClick={run} loading={busy}>开始诊断</Button>
      </div>
      {error && <p role="alert" className="mt-2 text-sm text-destructive">{error}</p>}
      {result && (
        <div className="mt-3 space-y-2">
          <p className={cn("text-sm font-medium", result.ok ? "text-emerald-600 dark:text-emerald-400" : "text-destructive")}>
            {result.ok ? "链路正常" : `失败类型：${result.error_type} · ${result.suggestion}`}
          </p>
          <ul className="space-y-1 text-xs">
            {result.layers.map((l) => (
              <li key={l.layer} className="flex items-start gap-2">
                <span className={cn("w-4 shrink-0 text-center font-mono", l.ok ? "text-emerald-500" : "text-destructive")}>{l.ok ? "✓" : "✗"}</span>
                <span className="w-20 shrink-0 font-mono text-muted-foreground">{l.layer}</span>
                <span className={l.ok ? "text-muted-foreground" : "text-destructive"}>{l.detail}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </Card>
  );
}

function StatusCard({
  name,
  icon: Icon,
  connected,
  detail,
  offlineNote,
}: {
  name: string;
  icon: React.ElementType;
  connected: boolean;
  detail?: string;
  offlineNote?: string;
}) {
  return (
    <Card className="p-4">
      <div className="flex items-center justify-between">
        <div className="flex min-w-0 items-center gap-2.5">
          <div className="rounded-lg bg-secondary p-2">
            <Icon size={16} className="text-foreground" />
          </div>
          <div className="min-w-0">
            <p className="text-sm font-medium text-foreground">{name}</p>
            <p className="truncate font-mono text-[11px] text-muted-foreground">
              {connected ? detail || "已连接" : offlineNote || "未连接"}
            </p>
          </div>
        </div>
        <span
          className={cn(
            "shrink-0 rounded-full border px-2 py-0.5 text-[10px]",
            connected
              ? "border-success/30 bg-success/10 text-success"
              : "border-destructive/30 bg-destructive/10 text-destructive",
          )}
        >
          {connected ? "在线" : "离线"}
        </span>
      </div>
    </Card>
  );
}

/** 模型角色卡：把主力/辅助模型的分工讲清楚 */
function ModelRoleCard({
  icon: Icon,
  accent,
  roleLabel,
  provider,
  model,
  connected,
  duties,
  note,
}: {
  icon: React.ElementType;
  accent?: boolean;
  roleLabel: string;
  provider: string;
  model: string;
  connected: boolean;
  duties: string[];
  note?: string;
}) {
  return (
    <Card className={cn("p-5", accent && "border-brand/30")}>
      <div className="flex items-start justify-between">
        <div className="flex items-center gap-2.5">
          <div
            className={cn(
              "rounded-lg p-2",
              accent ? "bg-brand/10 text-brand" : "bg-secondary text-foreground",
            )}
          >
            <Icon size={18} />
          </div>
          <div>
            <p className="text-sm font-semibold text-foreground">{roleLabel}</p>
            <p className="font-mono text-xs text-muted-foreground">
              {provider} · {model || "未配置"}
            </p>
          </div>
        </div>
        <span
          className={cn(
            "rounded-full border px-2 py-0.5 text-[10px]",
            connected
              ? "border-success/30 bg-success/10 text-success"
              : "border-destructive/30 bg-destructive/10 text-destructive",
          )}
        >
          {connected ? "● 在线" : "○ 离线"}
        </span>
      </div>
      <div className="mt-3 flex flex-wrap gap-1.5">
        {duties.map((d) => (
          <span key={d} className="rounded-full bg-secondary px-2 py-0.5 text-[11px] text-muted-foreground">
            {d}
          </span>
        ))}
      </div>
      {note && <p className="mt-2.5 text-xs text-muted-foreground">{note}</p>}
    </Card>
  );
}

const CONFIG_GROUPS: { label: string; icon: React.ElementType; match: (k: string) => boolean }[] = [
  { label: "模型", icon: Brain, match: (k) => k.includes("LLM") },
  { label: "Embedding", icon: Boxes, match: (k) => k.includes("EMBED") },
  { label: "向量存储", icon: Database, match: (k) => k.includes("VECTOR") || k.includes("QDRANT") || k.includes("FAISS") },
  { label: "基础设施", icon: Server, match: (k) => k.includes("REDIS") || k.includes("MYSQL") },
  { label: "爬取 / Agent", icon: Globe, match: (k) => k.includes("CRAWL") || k.includes("AGENT") || k.includes("MAX_CONCURRENT") },
  {
    label: "RAG 参数",
    icon: SlidersHorizontal,
    match: (k) => k.includes("RAG") || k.includes("RERANK") || k === "AI_CACHE_DAYS" || k === "LOG_LEVEL" || k === "API_AUTH_ENABLED",
  },
];

export default function SettingsPage() {
  const configQuery = useQuery({ queryKey: ["settings-config"], queryFn: api.getConfig });
  const statusQuery = useQuery({
    queryKey: ["service-status"],
    queryFn: api.getServiceStatus,
    refetchInterval: 60_000,
  });

  const config = configQuery.data?.config ?? {};
  const status = statusQuery.data;
  const main = status?.llm_provider;
  const aux = status?.aux_llm;

  return (
    <div className="mx-auto max-w-[1440px] p-4 lg:p-8">
      <PageHeader
        icon={Settings}
        eyebrow="系统 · Configuration"
        title="系统设置"
        subtitle="服务状态 · 模型角色 · 生效配置"
        actions={
          <Button
            variant="outline"
            size="sm"
            onClick={() => {
              configQuery.refetch();
              statusQuery.refetch();
            }}
          >
            <RefreshCw className="h-4 w-4" /> 刷新
          </Button>
        }
      />

      <SetupGuide />
      <DiagnoseCard />
      <Card className="mb-5 p-4 text-sm leading-relaxed">
        <p>这里展示当前生效的配置。请在后端环境变量或 backend/.env 中修改，重启后端后刷新此页。</p>
        <p className="mt-1 text-muted-foreground">MySQL：启动服务并配置 MYSQL_URL；Redis：启动服务并配置 REDIS_URL；主力模型：配置对应的 API Key 和地址。辅助模型可选。</p>
        <p className="mt-1 text-muted-foreground">正文存储在本机；使用云端模型时，任务、问题及相关正文会发送给所选模型服务商。</p>
        {main?.error && <p role="alert" className="mt-2 text-destructive">主力模型：{main.error}</p>}
        {(configQuery.isError || statusQuery.isError) && <p role="alert" className="mt-2 text-destructive">配置或服务状态加载失败，请重试。</p>}
      </Card>
      <div className="grid gap-6 lg:grid-cols-[340px_minmax(0,1fr)]">
        {/* 左栏：服务状态 + 模型分工 */}
        <div className="space-y-3">
          <h2 className="font-mono text-[11px] uppercase tracking-[0.18em] text-muted-foreground">服务状态</h2>
          {statusQuery.isLoading ? (
            <div className="space-y-3">
              {Array.from({ length: 3 }).map((_, i) => (
                <Skeleton key={i} className="h-[72px]" />
              ))}
            </div>
          ) : (
            <>
              <StatusCard
                name="Redis"
                icon={Server}
                connected={!!status?.redis?.connected}
                detail={status?.redis?.version ? `v${status.redis.version}` : undefined}
              />
              <StatusCard
                name="MySQL"
                icon={Database}
                connected={!!status?.mysql?.connected}
                detail={status?.mysql?.version ? `v${status.mysql.version.split("-")[0]}` : undefined}
              />
              <StatusCard
                name={`主力模型（${main?.provider ?? "?"}）`}
                icon={Cloud}
                connected={!!main?.connected}
                detail={main?.model}
              />
              {aux && (
                <StatusCard
                  name={`辅助模型（${aux.provider ?? "—"}）`}
                  icon={Brain}
                  connected={!!aux.connected}
                  detail={aux.enabled ? aux.model : undefined}
                  offlineNote={aux.enabled ? "离线 · 回退主模型" : "未启用"}
                />
              )}
            </>
          )}
          <h2 className="pt-3 font-mono text-[11px] uppercase tracking-[0.18em] text-muted-foreground">模型分工</h2>
          <ModelRoleCard
            icon={Cloud}
            accent
            roleLabel="主力模型"
            provider={main?.provider ?? config.LLM_PROVIDER ?? "—"}
            model={main?.model || config.LLM_MODEL || ""}
            connected={!!main?.connected}
            duties={["Agent 推理与工具调用", "结构化提取", "RAG 回答", "报告生成"]}
            note="关键路径由主力模型（云 API）承担；辅助模型不可用时自动回退到这里。"
          />
          {(aux?.enabled || config.AUX_LLM_PROVIDER) && (
            <ModelRoleCard
              icon={Brain}
              roleLabel="辅助模型（本地）"
              provider={aux?.provider ?? config.AUX_LLM_PROVIDER ?? "—"}
              model={aux?.model || config.AUX_LLM_MODEL || ""}
              connected={!!aux?.connected}
              duties={["上下文压缩摘要", "RAG 查询改写"]}
              note="廉价后台任务路由到本地 Ollama，零 token 成本；不可用时自动回退主力模型。"
            />
          )}
        </div>

        {/* 右栏：生效配置 */}
        <div className="min-w-0">
          <h2 className="mb-3 font-mono text-[11px] uppercase tracking-[0.18em] text-muted-foreground">生效配置</h2>
          {configQuery.isLoading ? (
            <Skeleton className="h-40 w-full" />
          ) : (
            <div className="grid gap-3 md:grid-cols-2">
              {CONFIG_GROUPS.map((group) => {
                const entries = Object.entries(config).filter(([k]) => group.match(k));
                if (entries.length === 0) return null;
                return (
                  <Card key={group.label} className="overflow-hidden">
                    <div className="flex items-center gap-2 border-b border-border px-4 py-2.5">
                      <group.icon className="h-3.5 w-3.5 text-muted-foreground" />
                      <span className="text-sm font-medium text-foreground">{group.label}</span>
                      <span className="ml-auto text-[10px] text-muted-foreground">{entries.length} 项</span>
                    </div>
                    <div className="px-4 py-2">
                      {entries.map(([k, v]) => (
                        <div key={k} className="flex items-baseline justify-between gap-3 border-b border-border/40 py-1.5 last:border-0">
                          <span className="shrink-0 font-mono text-[11px] text-muted-foreground">{k}</span>
                          <span className="truncate text-right font-mono text-xs text-foreground">
                            {typeof v === "boolean" ? (v ? "启用" : "关闭") : String(v) || "—"}
                          </span>
                        </div>
                      ))}
                    </div>
                  </Card>
                );
              })}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

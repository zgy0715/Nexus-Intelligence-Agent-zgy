/**
 * API 客户端 — 支持 REST + SSE 实时进度
 */

import type {
  CrawlResult,
  ChatMessage,
  MonitorStats,
  ServiceStatus,
  AgentEvent,
  AgentEventReplay,
  AgentRunSummary,
  BatchEvent,
  QueryStreamEvent,
  TimeseriesPoint,
  Schedule,
  SchedulePayload,
  CrawlGraph,
  CostReport,
  SiteChange,
  UnifiedTaskSummary,
  UnifiedTaskDetail,
  UnifiedTaskKind,
  UnifiedTaskStatus,
  TaskEventsResponse,
  Project,
  Topic,
  TopicReportSummary,
  TopicReportDetail,
  SetupChecklist,
  DiagnoseResult,
  DataVersion,
} from '@/types';
import { apiErrorMessage, SSE_RECONNECTING_MESSAGE } from './errors';

const BASE_URL = (import.meta.env.VITE_API_BASE_URL as string | undefined)?.replace(/\/$/, '') || '/api';

// 可选鉴权：后端配置 API_AUTH_TOKEN 后，这里通过 VITE_API_TOKEN 提供 X-API-Token
const API_TOKEN = import.meta.env.VITE_API_TOKEN as string | undefined;

// 当前项目 / 知识库（个人版多主题隔离）：所有请求自动带 X-Project-Id
let _projectId =
  (typeof localStorage !== 'undefined' && localStorage.getItem('nia-project-id')) || '';

export function getApiProjectId(): string {
  return _projectId;
}

export function setApiProjectId(id: string): void {
  _projectId = id || '';
  if (typeof localStorage === 'undefined') return;
  if (_projectId) localStorage.setItem('nia-project-id', _projectId);
  else localStorage.removeItem('nia-project-id');
}

function authHeaders(): Record<string, string> {
  const headers: Record<string, string> = {};
  if (API_TOKEN) headers['X-API-Token'] = API_TOKEN;
  if (_projectId) headers['X-Project-Id'] = _projectId;
  return headers;
}

function appendQuery(path: string, params: Record<string, string | number | undefined>): string {
  const [base = '', query = ''] = path.split('?');
  const sp = new URLSearchParams(query);
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== '') sp.set(k, String(v));
  }
  const qs = sp.toString();
  return qs ? `${base}?${qs}` : base;
}

/**
 * SSE 端点的鉴权 URL。浏览器 EventSource 无法携带自定义请求头，
 * 后端（app.py api_token_guard）额外接受 ?token= 查询参数；项目用 project_id 查询参数。
 */
function sseUrl(path: string): string {
  return `${BASE_URL}${appendQuery(path, {
    token: API_TOKEN || undefined,
    project_id: _projectId || undefined,
  })}`;
}

/** 生成一次提交的幂等键（重复提交/重试复用可避免重复创建任务） */
export function newIdempotencyKey(): string {
  return globalThis.crypto?.randomUUID?.() ?? `${Date.now()}-${Math.random().toString(36).slice(2)}`;
}

/** 通用 SSE 订阅（约定终止符 data: [DONE]）。返回清理函数。 */
function subscribeSSE<T>(
  path: string,
  onMessage: (data: T) => void,
  onDone: () => void,
  onError: (error: string) => void,
): () => void {
  let finished = false;
  const es = new EventSource(sseUrl(path));
  es.onmessage = (event) => {
    if (event.data === '[DONE]') {
      finished = true;
      es.close();
      onDone();
      return;
    }
    try {
      onMessage(JSON.parse(event.data) as T);
    } catch {
      /* 忽略心跳/非法帧，不让单个坏帧中断整条流 */
    }
  };
  es.onerror = () => {
    if (finished) return;
    if (es.readyState === EventSource.CONNECTING) {
      onError(SSE_RECONNECTING_MESSAGE);
      return;
    }
    es.close();
    onError('连接中断');
  };
  return () => {
    finished = true;
    es.close();
  };
}

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const res = await fetch(`${BASE_URL}${path}`, {
    ...options,
    headers: { 'Content-Type': 'application/json', ...authHeaders(), ...(options?.headers as Record<string, string> | undefined) },
  });
  if (!res.ok) {
    // 尽量还原后端返回的 detail 字段，而不是把整段 JSON 拼进消息
    const raw = await res.text().catch(() => '');
    throw new Error(apiErrorMessage(raw, res.status));
  }
  const text = await res.text();
  if (!text) {
    throw new Error(`API 返回了空响应: ${path}`);
  }
  return JSON.parse(text) as T;
}

export interface AgentStartParams {
  goal: string;
  seeds: string[];
  max_pages?: number;
  max_depth?: number;
  use_js?: boolean;
}

export interface BatchCrawlParams {
  seeds: string[];
  instruction?: string;
  use_js?: boolean;
  max_depth?: number;
  max_pages?: number;
  same_domain_only?: boolean;
  schema?: { name: string; type?: string; required?: boolean; description?: string; example?: string }[];
}

export const api = {
  // ── 自主 Agent ──────────────────────────────────────────────────

  startAgent(params: AgentStartParams, idempotencyKey?: string) {
    return request<{ run_id: string; status: string; goal: string; seeds: string[]; deduplicated?: boolean }>('/agent', {
      method: 'POST',
      headers: idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : undefined,
      body: JSON.stringify(params),
    });
  },

  subscribeAgent(
    runId: string,
    onEvent: (e: AgentEvent) => void,
    onDone: () => void,
    onError: (err: string) => void,
    afterSeq = 0,
  ) {
    return subscribeSSE<AgentEvent>(`/agent/${runId}/stream${afterSeq > 0 ? `?after=${afterSeq}` : ''}`, onEvent, onDone, onError);
  },

  cancelAgent(runId: string) {
    return request<{ message: string }>(`/agent/${runId}/cancel`, { method: 'POST' });
  },

  listAgentRuns(limit = 20) {
    return request<{ runs: AgentRunSummary[] }>(`/agent?limit=${limit}`);
  },

  /** 历史回放：读取某次运行的完整事件列表（内存优先，回退 Redis Stream / 保存的报告快照） */
  getAgentEvents(runId: string, after = 0, limit = 500) {
    return request<AgentEventReplay>(`/agent/${runId}/events?after=${after}&limit=${limit}`);
  },

  // ── 爬取 ────────────────────────────────────────────────────────

  batchCrawl(params: BatchCrawlParams, idempotencyKey?: string) {
    return request<{ task_id: string; status: string; seeds: string[]; deduplicated?: boolean }>('/crawl/batch', {
      method: 'POST',
      headers: idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : undefined,
      body: JSON.stringify(params),
    });
  },

  subscribeBatch(
    taskId: string,
    onEvent: (e: BatchEvent) => void,
    onDone: () => void,
    onError: (err: string) => void,
    afterSeq = 0,
  ) {
    return subscribeSSE<BatchEvent>(`/crawl/batch/${taskId}/stream${afterSeq > 0 ? `?after=${afterSeq}` : ''}`, onEvent, onDone, onError);
  },

  cancelBatch(taskId: string) {
    return request<{ message: string; status: string }>(`/crawl/batch/${taskId}/cancel`, {
      method: 'POST',
    });
  },

  // ── 问答 ────────────────────────────────────────────────────────

  /**
   * 流式问答（POST SSE）。EventSource 不支持 POST，这里用 fetch + ReadableStream
   * 手工解析 SSE 帧：sources → delta* → done（终止符 data: [DONE]）。
   * @returns abort 函数（停止生成）
   */
  streamQuery(
    question: string,
    onEvent: (e: QueryStreamEvent) => void,
    signal?: AbortSignal,
    opts?: { sessionId?: string; knowledgeOnly?: boolean },
  ): () => void {
    const controller = new AbortController();
    const onAbort = () => controller.abort();
    signal?.addEventListener('abort', onAbort);

    (async () => {
      let reader: ReadableStreamDefaultReader<Uint8Array> | undefined;
      try {
        const res = await fetch(`${BASE_URL}/query/stream`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', ...authHeaders() },
          body: JSON.stringify({
            question,
            session_id: opts?.sessionId || undefined,
            knowledge_only: Boolean(opts?.knowledgeOnly),
          }),
          signal: controller.signal,
        });
        if (!res.ok || !res.body) {
          const raw = await res.text().catch(() => '');
          onEvent({ type: 'error', message: apiErrorMessage(raw, res.status) });
          return;
        }
        reader = res.body.getReader();
        const decoder = new TextDecoder();
        let buffer = '';
        let finished = false;
        let terminal = false;
        while (!finished) {
          const { done, value } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          buffer = buffer.replace(/\r\n/g, '\n');
          const blocks = buffer.split('\n\n');
          buffer = blocks.pop() ?? '';
          for (const block of blocks) {
            const line = block.split('\n').find((l) => l.startsWith('data: '));
            if (!line) continue;
            const payload = line.slice(6);
            if (payload === '[DONE]') {
              finished = true;
              break;
            }
            try {
              const event = JSON.parse(payload) as QueryStreamEvent;
              if (event.type === 'done' || event.type === 'error') terminal = true;
              onEvent(event);
            } catch {
              /* 跳过坏帧 */
            }
          }
        }
        if (!terminal && !controller.signal.aborted) {
          onEvent({ type: 'error', message: '回答连接意外结束，已保留收到的内容，请重试' });
        }
      } catch (e) {
        if (!(e instanceof DOMException && e.name === 'AbortError')) {
          onEvent({ type: 'error', message: e instanceof Error ? e.message : String(e) });
        }
      } finally {
        await reader?.cancel().catch(() => {});
        reader?.releaseLock();
        signal?.removeEventListener('abort', onAbort);
      }
    })();

    return () => controller.abort();
  },

  getQueryHistory(limit = 50, sessionId?: string) {
    return request<{ history: ChatMessage[] }>(
      appendQuery('/query/history', { limit, session_id: sessionId }),
    );
  },

  getQuerySessions() {
    return request<{ sessions: { session_id: string; title: string; count: number; updated_at?: string }[] }>(
      '/query/sessions',
    );
  },

  clearChatHistory(sessionId?: string) {
    return request<{ message: string }>(appendQuery('/query/history', { session_id: sessionId }), { method: 'DELETE' });
  },

  // ── 数据 ────────────────────────────────────────────────────────

  getData(
    page: number,
    pageSize: number,
    search?: string,
    signal?: AbortSignal,
    filters?: { domain?: string; indexStatus?: string; taskId?: string; since?: string; until?: string },
  ) {
    const params: Record<string, string | number | undefined> = {
      page, page_size: pageSize, search: search || undefined,
      domain: filters?.domain || undefined, index_status: filters?.indexStatus || undefined,
      task_id: filters?.taskId || undefined, since: filters?.since || undefined, until: filters?.until || undefined,
    };
    return request<{ total: number; page: number; page_size: number; data: CrawlResult[] }>(
      appendQuery('/data', params),
      { signal },
    );
  },

  getDataItem(dataId: string) {
    return request<CrawlResult>(`/data/${encodeURIComponent(dataId)}`);
  },

  /** 知识库总览统计（数据浏览页顶部卡片） */
  getDataStats() {
    return request<{
      total: number; domains: number; chars: number; latest: string | null;
      index?: { indexed: number; failed: number; pending: number };
    }>('/data/stats');
  },

  previewExport(filters: { search?: string; domain?: string; indexStatus?: string; taskId?: string } = {}) {
    return request<{ total: number; max_rows: number; too_large: boolean }>(
      appendQuery('/data/export/preview', {
        search: filters.search || undefined, domain: filters.domain || undefined,
        index_status: filters.indexStatus || undefined, task_id: filters.taskId || undefined,
      }),
    );
  },

  getDataVersions(dataId: string) {
    return request<{ data_id: string; versions: DataVersion[] }>(`/data/${encodeURIComponent(dataId)}/versions`);
  },

  patchExtracted(dataId: string, extractedData: Record<string, unknown>, note = '') {
    return request<CrawlResult>(`/data/${encodeURIComponent(dataId)}/extracted`, {
      method: 'PATCH',
      body: JSON.stringify({ extracted_data: extractedData, note }),
    });
  },

  reextractData(dataId: string, instruction?: string) {
    return request<{ data_id: string; extracted_data: Record<string, unknown>; evidence: Record<string, string>; validation_errors: string[] }>(
      `/data/${encodeURIComponent(dataId)}/reextract`,
      { method: 'POST', body: JSON.stringify(instruction ? { instruction } : {}) },
    );
  },

  reindexData(dataId: string) {
    return request<{ data_id: string; index_status: string; message: string }>(
      `/data/${encodeURIComponent(dataId)}/reindex`,
      { method: 'POST' },
    );
  },

  reindexFailed() {
    return request<{ queued: number }>('/data/reindex-failed', { method: 'POST' });
  },

  // ── 任务中心（统一 Agent / 批量 / 单页任务） ──────────────────────

  listTasks(params: { limit?: number; offset?: number; kind?: UnifiedTaskKind; status?: UnifiedTaskStatus } = {}) {
    const q = new URLSearchParams();
    if (params.limit != null) q.set('limit', String(params.limit));
    if (params.offset != null) q.set('offset', String(params.offset));
    if (params.kind) q.set('kind', params.kind);
    if (params.status) q.set('status', params.status);
    const qs = q.toString();
    return request<{ tasks: UnifiedTaskSummary[]; has_more: boolean; offset: number; limit: number }>(
      `/tasks${qs ? `?${qs}` : ''}`,
    );
  },

  getTask(taskId: string) {
    return request<UnifiedTaskDetail>(`/tasks/${encodeURIComponent(taskId)}`);
  },

  getTaskEvents(taskId: string, after = 0, limit = 100) {
    return request<TaskEventsResponse>(`/tasks/${encodeURIComponent(taskId)}/events?after=${after}&limit=${limit}`);
  },

  retryTask(taskId: string) {
    return request<{ task_id: string; kind: UnifiedTaskKind; status: string; retry_of: string }>(
      `/tasks/${encodeURIComponent(taskId)}/retry`,
      { method: 'POST' },
    );
  },

  // ── 监控 ────────────────────────────────────────────────────────

  getMonitorStats() {
    return request<MonitorStats>('/monitor/stats');
  },

  /** 知识库站点构成：默认取全部历史（大窗口），而非仅当天 */
  getMonitorDomains(days = 3650) {
    return request<{ domains: { domain: string; count: number }[] }>(`/monitor/domains?days=${days}`);
  },

  /** 按天聚合的采集活跃度热力图（站点变更数 + 爬取任务数） */
  getMonitorHeatmap(days = 84) {
    return request<{ heatmap: { date: string; changes: number; tasks: number }[] }>(
      `/monitor/heatmap?days=${days}`,
    );
  },

  getMonitorAlert() {
    return request<{ alert: string | null }>('/monitor/alert');
  },

  getMonitorTimeseries(days = 14) {
    return request<{ series: TimeseriesPoint[] }>(`/monitor/timeseries?days=${days}`);
  },

  getMonitorGraph() {
    return request<CrawlGraph>('/monitor/graph');
  },

  getMonitorCost() {
    return request<CostReport>('/monitor/cost');
  },

  getMonitorChanges(limit = 50) {
    return request<{ changes: SiteChange[] }>(`/monitor/changes?limit=${limit}`);
  },

  // ── 定时采集 ────────────────────────────────────────────────────

  listSchedules() {
    return request<{ schedules: Schedule[] }>('/schedules');
  },

  createSchedule(payload: SchedulePayload) {
    return request<Schedule>('/schedules', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },

  updateSchedule(id: string, patch: Partial<SchedulePayload>) {
    return request<Schedule>(`/schedules/${id}`, {
      method: 'PATCH',
      body: JSON.stringify(patch),
    });
  },

  deleteSchedule(id: string) {
    return request<{ message: string }>(`/schedules/${id}`, { method: 'DELETE' });
  },

  runSchedule(id: string) {
    return request<{ message: string }>(`/schedules/${id}/run`, { method: 'POST' });
  },

  // ── 导出 ────────────────────────────────────────────────────────

  /** 数据导出下载地址（按筛选条件；带鉴权 token 与项目） */
  dataExportUrl(
    format: 'json' | 'csv',
    filters: { search?: string; domain?: string; indexStatus?: string; taskId?: string } = {},
  ): string {
    return sseUrl(appendQuery(`/data/export?format=${format}`, {
      search: filters.search || undefined, domain: filters.domain || undefined,
      index_status: filters.indexStatus || undefined, task_id: filters.taskId || undefined,
    }));
  },

  // ── 设置 ────────────────────────────────────────────────────────

  getConfig() {
    return request<{ config: Record<string, string> }>('/settings/config');
  },

  getServiceStatus() {
    return request<ServiceStatus>('/settings/status');
  },

  getSetupChecklist() {
    return request<SetupChecklist>('/settings/setup');
  },

  networkDiagnose(url: string) {
    return request<DiagnoseResult>('/settings/network-diagnose', {
      method: 'POST',
      body: JSON.stringify({ url }),
    });
  },

  // ── 项目 / 知识库 ──────────────────────────────────────────────

  listProjects() {
    return request<{ projects: Project[]; default_id: string; counts?: Record<string, number> }>('/projects');
  },

  createProject(name: string, description = '') {
    return request<Project>('/projects', { method: 'POST', body: JSON.stringify({ name, description }) });
  },

  updateProject(id: string, patch: { name?: string; description?: string }) {
    return request<Project>(`/projects/${encodeURIComponent(id)}`, {
      method: 'PATCH',
      body: JSON.stringify(patch),
    });
  },

  deleteProject(id: string) {
    return request<{ message: string }>(`/projects/${encodeURIComponent(id)}`, { method: 'DELETE' });
  },

  // ── 主题订阅 ───────────────────────────────────────────────────

  listTopics() {
    return request<{ topics: Topic[] }>('/topics');
  },

  createTopic(payload: {
    name: string; description?: string; sources: string[]; keywords?: string[];
    interval_minutes?: number; max_pages?: number; max_depth?: number;
    report_template?: string; enabled?: boolean;
  }) {
    return request<Topic>('/topics', { method: 'POST', body: JSON.stringify(payload) });
  },

  updateTopic(id: string, patch: Partial<{
    name: string; description: string; sources: string[]; keywords: string[];
    interval_minutes: number; max_pages: number; max_depth: number;
    report_template: string; enabled: boolean;
  }>) {
    return request<Topic>(`/topics/${encodeURIComponent(id)}`, { method: 'PATCH', body: JSON.stringify(patch) });
  },

  deleteTopic(id: string) {
    return request<{ message: string }>(`/topics/${encodeURIComponent(id)}`, { method: 'DELETE' });
  },

  runTopic(id: string) {
    return request<{ message: string; task_id: string; schedule_id: string }>(
      `/topics/${encodeURIComponent(id)}/run`,
      { method: 'POST' },
    );
  },

  listTopicReports(topicId: string) {
    return request<{ reports: TopicReportSummary[] }>(`/topics/${encodeURIComponent(topicId)}/reports`);
  },

  getTopicReport(topicId: string, reportId: string) {
    return request<TopicReportDetail>(`/topics/${encodeURIComponent(topicId)}/reports/${encodeURIComponent(reportId)}`);
  },

  topicReportExportUrl(topicId: string, reportId: string, format: 'md' | 'json' = 'md') {
    return sseUrl(`/topics/${encodeURIComponent(topicId)}/reports/${encodeURIComponent(reportId)}/export?format=${format}`);
  },

  /** 统一取消任务（Agent / 批量 / 单页） */
  cancelTask(taskId: string) {
    return request<{ message: string; status: string }>(`/tasks/${encodeURIComponent(taskId)}/cancel`, { method: 'POST' });
  },
};

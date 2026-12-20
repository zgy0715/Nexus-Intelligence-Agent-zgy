import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { toast } from 'sonner';
import { api } from '../src/api/client';
import TaskDetailPage from '../src/pages/TaskDetailPage';
import type { BatchEvent, TaskEventsResponse, UnifiedTaskDetail } from '../src/types';

vi.mock('../src/api/client', () => ({
  api: {
    getTask: vi.fn(),
    getTaskEvents: vi.fn(),
    retryTask: vi.fn(),
    subscribeAgent: vi.fn(),
    subscribeBatch: vi.fn(),
    cancelAgent: vi.fn(),
    cancelBatch: vi.fn(),
  },
}));
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() } }));
vi.mock('../src/features/agent/Timeline', () => ({
  Timeline: ({ events }: { events: unknown[] }) => <div data-testid="timeline">{events.length} 条事件</div>,
}));

const detail = (patch: Partial<UnifiedTaskDetail>): UnifiedTaskDetail => ({
  id: 't1',
  kind: 'agent',
  status: 'completed',
  raw_status: 'finished',
  title: '历史任务',
  created_at: '2026-12-18T08:00:00',
  config: { goal: '历史任务', seeds: ['https://example.org'], max_pages: 5, max_depth: 1, use_js: false },
  summary: { pages_used: 4, steps_used: 5, finding_count: 1 },
  message: '',
  error: '',
  events: { streaming: false, retention_hours: 24 },
  can_cancel: false,
  can_retry: true,
  report: '',
  findings: [],
  ...patch,
});

const eventsPayload = (patch: Partial<TaskEventsResponse> = {}): TaskEventsResponse => ({
  task_id: 't1',
  kind: 'agent',
  status: 'completed',
  finished: true,
  events: [],
  next_after: 0,
  has_more: false,
  events_available: false,
  events_expired: true,
  incomplete: true,
  message: '',
  snapshot: null,
  ...patch,
});

beforeEach(() => vi.clearAllMocks());
afterEach(cleanup);

function renderDetail(id = 't1') {
  return render(
    <MemoryRouter initialEntries={[`/tasks/${id}`]}>
      <Routes>
        <Route path="/tasks/:taskId" element={<TaskDetailPage />} />
      </Routes>
    </MemoryRouter>,
  );
}

it('recovers a saved report after event expiry instead of staying running', async () => {
  vi.mocked(api.getTask).mockResolvedValue(detail({
    status: 'completed',
    report: '# 历史报告\n- 关键结论',
    findings: [{ title: '发现一', url: 'https://example.org/1', data: { a: 1 } }],
  }));
  vi.mocked(api.getTaskEvents).mockResolvedValue(eventsPayload({
    status: 'completed',
    message: '事件回放已过期（事件仅保留 24 小时），已恢复保存的报告与摘要',
  }));
  renderDetail();
  expect(await screen.findByText(/事件回放已过期/)).toBeTruthy();
  expect(screen.getByText('关键结论')).toBeTruthy();
  expect(screen.getByText('发现一')).toBeTruthy();
  expect(screen.queryByText('运行中')).toBeNull();
  expect(api.subscribeAgent).not.toHaveBeenCalled();
  expect(screen.getByRole('button', { name: /重试任务/ })).toBeTruthy();
});

it('shows interrupted tasks as recoverable and retries them with saved config', async () => {
  vi.mocked(api.getTask).mockResolvedValue(detail({
    id: 'b1',
    kind: 'batch',
    title: '批量任务',
    status: 'interrupted',
    raw_status: 'running',
    config: { seeds: ['https://example.org'], instruction: '', max_pages: 3, max_depth: 0, use_js: false, same_domain_only: true },
    summary: { pages_crawled: 1, pages_stored: 1, pages_indexed: 1, findings: 0 },
  }));
  vi.mocked(api.getTaskEvents).mockResolvedValue(eventsPayload({
    task_id: 'b1',
    kind: 'batch',
    status: 'interrupted',
    message: '批量任务的实时事件仅在进程内存保留，重启或清理后不可回放；已恢复任务状态与统计快照。',
  }));
  vi.mocked(api.retryTask).mockResolvedValue({ task_id: 'b-new', kind: 'batch', status: 'running', retry_of: 'b1' });
  renderDetail('b1');
  expect(await screen.findByText('已中断')).toBeTruthy();
  expect(screen.queryByText('运行中')).toBeNull();
  const retry = screen.getByRole('button', { name: /重试任务/ });
  fireEvent.click(retry);
  await waitFor(() => expect(api.retryTask).toHaveBeenCalledWith('b1'));
  expect(toast.success).toHaveBeenCalled();
  // 重试后导航到新任务详情页并加载新任务快照
  await waitFor(() => expect(api.getTask).toHaveBeenLastCalledWith('b-new'));
});

it('restores a running batch from server snapshot and resumes SSE after the last seq', async () => {
  let emit: (ev: BatchEvent) => void = () => {};
  vi.mocked(api.getTask)
    .mockResolvedValueOnce(detail({
      id: 'b-live',
      kind: 'batch',
      title: '批量运行中',
      status: 'running',
      raw_status: 'running',
      can_cancel: true,
      can_retry: false,
      events: { streaming: true, retention_hours: 24 },
      config: { seeds: ['https://example.org'], instruction: '', max_pages: 3, max_depth: 0, use_js: false, same_domain_only: true },
      summary: { pages_crawled: 1, pages_stored: 1, pages_indexed: 1, findings: 0 },
    }))
    .mockResolvedValue(detail({
      id: 'b-live',
      kind: 'batch',
      title: '批量运行中',
      status: 'completed',
      raw_status: 'completed',
      can_cancel: false,
      can_retry: true,
      events: { streaming: false, retention_hours: 24 },
    }));
  vi.mocked(api.getTaskEvents).mockResolvedValue(eventsPayload({
    task_id: 'b-live',
    kind: 'batch',
    status: 'running',
    finished: false,
    events: [
      { seq: 1, event: 'start', seeds: ['https://example.org'] },
      { seq: 2, event: 'page', url: 'https://example.org', title: '首页', chars: 100, stored: true, indexed: true },
    ],
    next_after: 2,
    events_available: true,
    events_expired: false,
    incomplete: false,
    message: '',
  }));
  vi.mocked(api.subscribeBatch).mockImplementation((_id, onEvent) => {
    emit = onEvent;
    return vi.fn();
  });
  renderDetail('b-live');
  expect(await screen.findByText('批量运行中')).toBeTruthy();
  await waitFor(() => expect(vi.mocked(api.subscribeBatch)).toHaveBeenCalled());
  expect(vi.mocked(api.subscribeBatch).mock.calls[0]?.[4]).toBe(2);
  expect(screen.getByText('运行中')).toBeTruthy();

  act(() => {
    emit({ seq: 3, event: 'page_error', url: 'https://example.org/missing', error: 'HTTP 404' });
    emit({ seq: 4, event: 'done', status: 'completed', pages_crawled: 1, elapsed: 1 });
  });
  expect(await screen.findByText(/HTTP 404/)).toBeTruthy();
  expect(await screen.findByText('已完成')).toBeTruthy();
  expect(screen.getByRole('button', { name: /重试任务/ })).toBeTruthy();
});

it('explains a missing task and links back to the task center', async () => {
  vi.mocked(api.getTask).mockRejectedValue(new Error('任务不存在'));
  renderDetail('gone');
  expect(await screen.findByText(/无法加载任务：任务不存在/)).toBeTruthy();
  expect(screen.getByRole('link', { name: /返回任务中心/ })).toBeTruthy();
});

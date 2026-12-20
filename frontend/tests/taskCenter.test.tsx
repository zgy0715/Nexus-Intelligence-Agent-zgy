import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { toast } from 'sonner';
import { api } from '../src/api/client';
import TasksPage from '../src/pages/TasksPage';
import type { UnifiedTaskSummary } from '../src/types';

vi.mock('../src/api/client', () => ({ api: { listTasks: vi.fn(), retryTask: vi.fn() } }));
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() } }));

const task = (patch: Partial<UnifiedTaskSummary>): UnifiedTaskSummary => ({
  id: 't1',
  kind: 'agent',
  status: 'completed',
  raw_status: 'finished',
  title: '跟踪 AI 公告',
  created_at: '2026-12-20T08:00:00',
  config: { goal: '跟踪 AI 公告', seeds: ['https://example.org'], max_pages: 6 },
  summary: { pages_used: 3, steps_used: 4, finding_count: 2 },
  events: { streaming: false, retention_hours: 24 },
  can_cancel: false,
  can_retry: true,
  ...patch,
});

beforeEach(() => {
  vi.clearAllMocks();
});
afterEach(cleanup);

function renderPage() {
  return render(
    <MemoryRouter initialEntries={['/tasks']}>
      <Routes>
        <Route path="/tasks" element={<TasksPage />} />
        <Route path="/tasks/:taskId" element={<div>新任务详情页</div>} />
      </Routes>
    </MemoryRouter>,
  );
}

it('lists unified tasks with truthful statuses and retry only for terminal tasks', async () => {
  vi.mocked(api.listTasks).mockResolvedValue({
    tasks: [
      task({ id: 'a1', title: '跟踪 AI 公告', status: 'running', raw_status: 'running', can_retry: false, can_cancel: true }),
      task({ id: 'b1', kind: 'batch', title: '提取标题', status: 'interrupted', raw_status: 'running', summary: { pages_crawled: 2, pages_stored: 2, pages_indexed: 2 } }),
      task({ id: 's1', kind: 'single', title: 'https://example.org/a', status: 'failed', raw_status: 'failed', error: '连接超时' }),
    ],
    has_more: false,
    offset: 0,
    limit: 20,
  });
  renderPage();
  expect(await screen.findByText('跟踪 AI 公告')).toBeTruthy();
  expect(screen.getByText('运行中')).toBeTruthy();
  expect(screen.getByText('已中断')).toBeTruthy();
  expect(screen.getByText('失败')).toBeTruthy();
  expect(screen.getByText(/后端重启或执行丢失/)).toBeTruthy();
  expect(screen.getAllByRole('button', { name: /重试/ })).toHaveLength(2);
  expect(screen.getAllByRole('link', { name: '查看详情' })).toHaveLength(3);
});

it('shows a database outage instead of an empty task list and can reload', async () => {
  vi.mocked(api.listTasks)
    .mockRejectedValueOnce(new Error('数据库不可用，无法读取任务列表，请检查 MySQL 连接后重试'))
    .mockResolvedValueOnce({ tasks: [task({ id: 'ok', title: '恢复后的任务' })], has_more: false, offset: 0, limit: 20 });
  renderPage();
  expect(await screen.findByText(/数据库不可用/)).toBeTruthy();
  expect(screen.queryByText('还没有任务记录')).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: '重新加载' }));
  expect(await screen.findByText('恢复后的任务')).toBeTruthy();
});

it('retries a failed task from its saved config and opens the new task', async () => {
  vi.mocked(api.listTasks).mockResolvedValue({
    tasks: [task({ id: 'old', status: 'failed', raw_status: 'error', can_retry: true })],
    has_more: false,
    offset: 0,
    limit: 20,
  });
  vi.mocked(api.retryTask).mockResolvedValue({ task_id: 'new', kind: 'agent', status: 'running', retry_of: 'old' });
  renderPage();
  fireEvent.click(await screen.findByRole('button', { name: /重试/ }));
  await waitFor(() => expect(api.retryTask).toHaveBeenCalledWith('old'));
  expect(await screen.findByText('新任务详情页')).toBeTruthy();
  expect(toast.success).toHaveBeenCalled();
});

it('does not create a second retry task on rapid double click', async () => {
  let resolve!: (value: { task_id: string; kind: 'agent'; status: string; retry_of: string }) => void;
  vi.mocked(api.listTasks).mockResolvedValue({
    tasks: [task({ id: 'old', status: 'failed', raw_status: 'error', can_retry: true })],
    has_more: false,
    offset: 0,
    limit: 20,
  });
  vi.mocked(api.retryTask).mockReturnValue(new Promise((r) => { resolve = r; }));
  renderPage();
  const retry = await screen.findByRole('button', { name: /重试/ });
  fireEvent.click(retry);
  fireEvent.click(retry);
  expect(api.retryTask).toHaveBeenCalledTimes(1);
  resolve({ task_id: 'only-once', kind: 'agent', status: 'running', retry_of: 'old' });
  expect(await screen.findByText('新任务详情页')).toBeTruthy();
});

it('copies the saved task configuration to the clipboard', async () => {
  const writeText = vi.fn().mockResolvedValue(undefined);
  Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
  vi.mocked(api.listTasks).mockResolvedValue({ tasks: [task({})], has_more: false, offset: 0, limit: 20 });
  renderPage();
  fireEvent.click(await screen.findByRole('button', { name: /配置/ }));
  await waitFor(() => expect(writeText).toHaveBeenCalled());
  expect(writeText.mock.calls[0]?.[0]).toContain('"max_pages": 6');
  expect(toast.success).toHaveBeenCalled();
});

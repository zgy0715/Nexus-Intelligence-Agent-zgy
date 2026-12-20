import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { api } from '../src/api/client';
import { toast } from 'sonner';
import CrawlPage from '../src/pages/CrawlPage';
import type { BatchEvent } from '../src/types';

vi.mock('../src/api/client', () => ({ api: { batchCrawl: vi.fn(), subscribeBatch: vi.fn(), cancelBatch: vi.fn() } }));
vi.mock('sonner', () => ({ toast: { success: vi.fn(), info: vi.fn(), error: vi.fn(), warning: vi.fn() } }));
let emit: (event: BatchEvent) => void;
let done: () => void;
beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(api.batchCrawl).mockResolvedValue({ task_id: 'task', status: 'running', seeds: [] });
  vi.mocked(api.subscribeBatch).mockImplementation((_id, onEvent, onDone) => { emit = onEvent; done = onDone; return vi.fn(); });
});
afterEach(cleanup);
async function start() {
  render(<CrawlPage />);
  fireEvent.change(screen.getByPlaceholderText(/https:\/\/www.anthropic.com/), { target: { value: 'https://example.org' } });
  fireEvent.click(screen.getByRole('button', { name: '开始爬取' }));
  await waitFor(() => expect(api.subscribeBatch).toHaveBeenCalled());
}

it.each(['failed', 'cancelled', 'partial'])('never shows a success toast for a %s batch', async status => {
  await start();
  act(() => {
    if (status === 'cancelled') emit({ event: 'cancelled' });
    else emit({ event: 'done', status, pages_crawled: status === 'partial' ? 1 : 0, findings: 0, elapsed: 1 });
    done();
  });
  const label = status === 'failed' ? '爬取未成功' : status === 'cancelled' ? '已取消' : '部分完成，请检查提示';
  expect(await screen.findByText(label)).toBeTruthy();
  expect(toast.success).not.toHaveBeenCalled();
});
it('shows persistence warnings instead of silently presenting every fetched page as saved', async () => {
  await start();
  act(() => {
    emit({ event: 'storage_error', url: 'https://example.org', error: '数据库不可用，未保存正文' });
    emit({ event: 'page', url: 'https://example.org', title: '页面', chars: 20, stored: false, indexed: false });
    emit({ event: 'done', status: 'failed', pages_crawled: 1, pages_stored: 0, pages_indexed: 0, findings: 0, elapsed: 1 });
    done();
  });
  expect(await screen.findByText('抓取成功，但未保存')).toBeTruthy();
  expect(screen.getByText('数据库不可用，未保存正文')).toBeTruthy();
});
it('prevents duplicate requests while waiting for task creation', async () => {
  let resolve!: (value: { task_id: string; status: string; seeds: string[] }) => void;
  vi.mocked(api.batchCrawl).mockReturnValue(new Promise(r => { resolve = r; }));
  render(<CrawlPage />);
  fireEvent.change(screen.getByPlaceholderText(/https:\/\/www.anthropic.com/), { target: { value: 'https://example.org' } });
  const submit = screen.getByRole('button', { name: '开始爬取' });
  fireEvent.click(submit);
  fireEvent.click(submit);
  expect(api.batchCrawl).toHaveBeenCalledOnce();
  await act(async () => resolve({ task_id: 'task', status: 'running', seeds: [] }));
});

it('removes the reconnect warning after events recover', async () => {
  await start();
  act(() => { vi.mocked(api.subscribeBatch).mock.calls[0]?.[3]('连接不稳定，正在重连…'); });
  expect(screen.getByRole('alert').textContent).toContain('重连');
  act(() => { emit({ event: 'done', status: 'completed', pages_crawled: 1, elapsed: 1, findings: 0 }); done(); });
  expect(screen.queryByRole('alert')).toBeNull();
  expect(toast.success).toHaveBeenCalledOnce();
});

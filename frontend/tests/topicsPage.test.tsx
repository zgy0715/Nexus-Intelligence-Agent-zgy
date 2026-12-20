import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { api } from '../src/api/client';
import TopicsPage from '../src/pages/TopicsPage';

vi.mock('../src/api/client', () => ({
  api: {
    listTopics: vi.fn(),
    createTopic: vi.fn(),
    updateTopic: vi.fn(),
    deleteTopic: vi.fn(),
    runTopic: vi.fn(),
    listTopicReports: vi.fn(),
    getTopicReport: vi.fn(),
    topicReportExportUrl: vi.fn(),
  },
}));
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() } }));

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(api.listTopics).mockResolvedValue({ topics: [] });
});
afterEach(cleanup);

it('shows the database error instead of an empty subscription list', async () => {
  vi.mocked(api.listTopics).mockRejectedValueOnce(new Error('数据库不可用'));
  render(<MemoryRouter><TopicsPage /></MemoryRouter>);
  expect(await screen.findByText(/主题加载失败：数据库不可用/)).toBeTruthy();
  expect(screen.queryByText('还没有主题订阅')).toBeNull();
});

it('fills the AI product update preset and creates a topic with sources', async () => {
  vi.mocked(api.createTopic).mockResolvedValue({ id: 't1', project_id: 'default', name: 'AI 产品更新', sources: [], interval_minutes: 720, enabled: true });
  render(<MemoryRouter><TopicsPage /></MemoryRouter>);
  fireEvent.click(await screen.findByRole('button', { name: /AI 产品更新模板/ }));
  expect((screen.getByPlaceholderText('例如：AI 产品更新') as HTMLInputElement).value).toBe('AI 产品更新');
  fireEvent.click(screen.getByRole('button', { name: '创建主题' }));
  await screen.findByText(/主题加载失败|AI 产品更新模板/);
  expect(api.createTopic).toHaveBeenCalledTimes(1);
  const payload = vi.mocked(api.createTopic).mock.calls[0]?.[0];
  expect(payload?.sources.length).toBeGreaterThanOrEqual(2);
  expect(payload?.keywords).toContain('模型');
});

import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, expect, it, vi } from 'vitest';
import MonitorPage from '../src/pages/MonitorPage';

vi.mock('../src/components/Chart', () => ({ Chart: () => null }));
vi.mock('../src/api/client', () => ({ api: {
  getMonitorStats: vi.fn().mockResolvedValue({ total_tasks: 0, degraded: true }),
  getMonitorDomains: vi.fn().mockResolvedValue({ domains: [] }),
  getMonitorTimeseries: vi.fn().mockResolvedValue({ series: [] }),
  getMonitorAlert: vi.fn().mockResolvedValue({ alert: null }),
  getMonitorGraph: vi.fn().mockResolvedValue({}),
  getMonitorCost: vi.fn().mockResolvedValue({ total: { total_tokens: 0 }, runs: [] }),
  getMonitorChanges: vi.fn().mockResolvedValue({ changes: [] }),
} }));
afterEach(cleanup);
it('keeps the outage visible in both the normal monitor and its fullscreen dashboard', async () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><MonitorPage /></QueryClientProvider>);
  expect(await screen.findByText(/统计连接异常/)).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: '大屏' }));
  expect(await screen.findByText(/数据库连接异常，历史指标暂不可用/)).toBeTruthy();
  for (const label of screen.getAllByText('总任务数')) expect(label.parentElement?.textContent).toContain('—');
  fireEvent.keyDown(window, { key: 'Escape' });
  expect(screen.queryByText(/数据库连接异常，历史指标暂不可用/)).toBeNull();
  client.clear();
});

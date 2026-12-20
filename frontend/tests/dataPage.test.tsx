import { cleanup, render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, expect, it, vi } from 'vitest';
import DataPage from '../src/pages/DataPage';

vi.mock('../src/api/client', () => ({ api: {
  getData: vi.fn().mockRejectedValue(new Error('数据库不可用')),
  getDataStats: vi.fn().mockRejectedValue(new Error('数据库不可用')),
  dataExportUrl: vi.fn().mockReturnValue('/api/data/export'),
} }));
afterEach(cleanup);
it('distinguishes a database outage from a genuinely empty knowledge base', async () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><DataPage /></QueryClientProvider>);
  expect(await screen.findByText('数据加载失败')).toBeTruthy();
  expect(screen.queryByText('没有数据')).toBeNull();
  expect(screen.getByRole('button', { name: '重新加载' })).toBeTruthy();
  client.clear();
});

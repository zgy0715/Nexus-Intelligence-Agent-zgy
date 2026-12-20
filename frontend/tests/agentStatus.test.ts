import { act, cleanup, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { toast } from 'sonner';
import { api } from '../src/api/client';
import { useAgentRun } from '../src/features/agent/useAgentRun';
import type { AgentEvent } from '../src/types';

vi.mock('../src/api/client', () => ({ api: { startAgent: vi.fn(), subscribeAgent: vi.fn(), getAgentEvents: vi.fn() } }));
vi.mock('sonner', () => ({ toast: { success: vi.fn(), info: vi.fn(), error: vi.fn() } }));
let emit: (event: AgentEvent) => void;
beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(api.startAgent).mockResolvedValue({ run_id: 'run', status: 'running', goal: 'goal', seeds: [] });
  vi.mocked(api.subscribeAgent).mockImplementation((_id, callback) => { emit = callback; return vi.fn(); });
});
afterEach(cleanup);
const end = (status: string): AgentEvent => ({ type: 'finish', seq: 2, status, reason: status, report: '', findings: [], finding_count: 0, pages_used: 0, steps_used: 0 });

it.each(['error', 'cancelled', 'partial', 'budget_exhausted', 'no_progress'])('keeps the backend terminal state %s', async status => {
  const { result } = renderHook(() => useAgentRun());
  await act(async () => { await result.current.start({ goal: 'goal', seeds: ['https://example.org'] }); });
  act(() => { if (status === 'error') emit({ type: 'error', seq: 1, message: '模型失败' }); emit(end(status)); });
  expect(result.current.snapshot.status).toBe(status);
  expect(toast.success).not.toHaveBeenCalled();
});

it('replay keeps an error terminal state instead of relabeling it completed', async () => {
  vi.mocked(api.getAgentEvents).mockResolvedValue({ run_id: 'run', finished: true, events: [end('error')] });
  const { result } = renderHook(() => useAgentRun());
  await act(async () => { await result.current.loadReplay('run'); });
  expect(result.current.snapshot.status).toBe('error');
  expect(toast.success).not.toHaveBeenCalled();
});

it('clears the reconnect warning when valid events resume', async () => {
  const { result } = renderHook(() => useAgentRun());
  await act(async () => { await result.current.start({ goal: 'goal', seeds: ['https://example.org'] }); });
  act(() => { vi.mocked(api.subscribeAgent).mock.calls[0]?.[3]('连接不稳定，正在重连…'); });
  expect(result.current.snapshot.error).toContain('重连');
  act(() => { emit(end('finished')); });
  expect(result.current.snapshot.error).toBe('');
  expect(result.current.snapshot.status).toBe('finished');
});

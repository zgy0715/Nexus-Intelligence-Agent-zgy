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

it('replay restores the saved report snapshot when events have expired', async () => {
  vi.mocked(api.getAgentEvents).mockResolvedValue({
    run_id: 'old',
    finished: true,
    status: 'finished',
    events: [],
    next_after: 0,
    has_more: false,
    events_available: false,
    events_expired: true,
    incomplete: true,
    message: '事件回放已过期（事件仅保留 24 小时），已恢复保存的报告与摘要',
    snapshot: {
      status: 'finished',
      goal: '历史目标',
      report: '# 历史报告\n关键结论',
      findings: [{ title: '发现一', url: 'https://example.org' }],
      pages_used: 4,
      steps_used: 5,
    },
  });
  const { result } = renderHook(() => useAgentRun());
  await act(async () => { await result.current.loadReplay('old'); });
  expect(result.current.snapshot.status).toBe('finished');
  expect(result.current.snapshot.report).toContain('关键结论');
  expect(result.current.snapshot.findings).toHaveLength(1);
  expect(result.current.snapshot.notice).toContain('过期');
});

it('replay pages through long event histories instead of silently dropping later events', async () => {
  vi.mocked(api.getAgentEvents)
    .mockResolvedValueOnce({
      run_id: 'long', finished: false, events: [
        { type: 'thought', seq: 1, text: 'a' },
        { type: 'thought', seq: 2, text: 'b' },
      ],
      next_after: 2, has_more: true,
    })
    .mockResolvedValueOnce({
      run_id: 'long', finished: true, status: 'finished',
      events: [{ type: 'finish', seq: 3, status: 'finished', reason: '完成', report: '最终报告', findings: [], finding_count: 0, pages_used: 1, steps_used: 1 }],
      next_after: 3, has_more: false,
    });
  const { result } = renderHook(() => useAgentRun());
  await act(async () => { await result.current.loadReplay('long'); });
  expect(api.getAgentEvents).toHaveBeenNthCalledWith(2, 'long', 2, 500);
  expect(result.current.snapshot.timeline.map(e => e.seq)).toEqual([1, 2, 3]);
  expect(result.current.snapshot.status).toBe('finished');
  expect(result.current.snapshot.report).toBe('最终报告');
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

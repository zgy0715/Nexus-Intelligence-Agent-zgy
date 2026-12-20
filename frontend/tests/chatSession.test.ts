import { act, cleanup, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api } from '../src/api/client';
import { mergeChatMessages, useChatSession } from '../src/features/query/useChatSession';
import type { QueryStreamEvent } from '../src/types';

vi.mock('../src/api/client', () => ({ api: { streamQuery: vi.fn() } }));
let emit: (event: QueryStreamEvent) => void;
const abort = vi.fn();
beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(api.streamQuery).mockImplementation((_question, callback) => { emit = callback; return abort; });
});
afterEach(cleanup);

describe('chat failure and persistence', () => {
  it('retains the question, partial answer and error after the request fails', () => {
    const { result } = renderHook(() => useChatSession(vi.fn()));
    act(() => { result.current.send('问题'); });
    act(() => { emit({ type: 'delta', text: '部分回答' }); emit({ type: 'error', message: '连接断开' }); });
    expect(result.current.streaming).toBe(false);
    expect(result.current.messages.map(m => m.content)).toEqual(['问题', '部分回答']);
    expect(result.current.messages[1]?.error).toBe('连接断开');
    act(() => { result.current.send('重新提问'); });
    expect(result.current.messages[1]?.error).toBe('连接断开');
    expect(result.current.messages).toHaveLength(4);
  });

  it('does not submit twice while the first request is starting', () => {
    const { result } = renderHook(() => useChatSession(vi.fn()));
    act(() => { result.current.send('问题'); result.current.send('问题'); });
    expect(api.streamQuery).toHaveBeenCalledTimes(1);
  });

  it('stopping preserves content and ignores late frames from the cancelled request', () => {
    const { result } = renderHook(() => useChatSession(vi.fn()));
    act(() => { result.current.send('问题'); });
    act(() => { emit({ type: 'delta', text: '部分回答' }); result.current.stop(); });
    act(() => { emit({ type: 'delta', text: '过期内容' }); });
    expect(abort).toHaveBeenCalledOnce();
    expect(result.current.messages[1]?.content).toBe('部分回答');
    expect(result.current.messages[1]?.notice).toContain('已停止');
    expect(result.current.streaming).toBe(false);
  });

  it('keeps a completed answer if database persistence fails', () => {
    const saved = vi.fn();
    const { result } = renderHook(() => useChatSession(saved));
    act(() => { result.current.send('问题'); });
    act(() => { emit({ type: 'delta', text: '完整答案' }); emit({ type: 'done', mode: 'rag', history_saved: false }); });
    expect(result.current.messages[1]?.content).toBe('完整答案');
    expect(result.current.messages[1]?.notice).toContain('保存失败');
    expect(saved).not.toHaveBeenCalled();
  });

  it('reconciles persisted message IDs without duplicating a question or answer', () => {
    const saved = vi.fn();
    const { result } = renderHook(() => useChatSession(saved));
    act(() => { result.current.send('问题'); });
    act(() => {
      emit({ type: 'delta', text: '答案' });
      emit({ type: 'done', mode: 'chat', history_saved: true, message_ids: ['u', 'a'] });
    });
    expect(saved).toHaveBeenCalledOnce();
    const merged = mergeChatMessages([{ id: 'u', role: 'user', content: '问题' }, { id: 'a', role: 'assistant', content: '答案' }], result.current.messages);
    expect(merged).toHaveLength(2);
    expect(merged[1]?.mode).toBe('chat');
  });
});

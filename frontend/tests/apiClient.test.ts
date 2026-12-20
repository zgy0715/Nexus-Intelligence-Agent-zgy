import { afterEach, expect, it, vi } from 'vitest';
import { waitFor } from '@testing-library/react';
import { api } from '../src/api/client';
import { apiErrorMessage } from '../src/api/errors';
import type { QueryStreamEvent } from '../src/types';

afterEach(() => vi.unstubAllGlobals());
it('displays FastAPI field validation messages instead of only HTTP 422', async () => {
  const raw = JSON.stringify({ detail: [{ loc: ['body', 'seeds'], msg: 'Value error, URL 不合法' }] });
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(raw, { status: 422 })));
  await expect(api.batchCrawl({ seeds: ['invalid'] })).rejects.toThrow('URL 不合法');
});
it('does not expose an HTML gateway error as a toast', () => {
  expect(apiErrorMessage('<html>internal gateway details</html>', 502)).toBe('请求失败: HTTP 502');
});
it('uses a useful missing-model error for streaming HTTP failures', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify({ detail: '请设置 DEEPSEEK_API_KEY' }), { status: 503 })));
  const events: QueryStreamEvent[] = [];
  api.streamQuery('问题', e => events.push(e));
  await waitFor(() => expect(events[0]).toEqual({ type: 'error', message: '请设置 DEEPSEEK_API_KEY' }));
});
it('detects premature stream EOF and preserves already delivered text', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('data: {"type":"delta","text":"部分"}\n\n')));
  const events: QueryStreamEvent[] = [];
  api.streamQuery('问题', e => events.push(e));
  await waitFor(() => expect(events.at(-1)?.type).toBe('error'));
  expect(events[0]).toEqual({ type: 'delta', text: '部分' });
});
it('handles CRLF frames and UTF-8 characters split across chunks', async () => {
  const bytes = new TextEncoder().encode('data: {"type":"delta","text":"回答"}\r\n\r\ndata: {"type":"done","mode":"rag"}\r\n\r\ndata: [DONE]\r\n\r\n');
  const body = new ReadableStream({ start(controller) {
    for (let i = 0; i < bytes.length; i += 7) controller.enqueue(bytes.slice(i, i + 7));
    controller.close();
  } });
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(body)));
  const events: QueryStreamEvent[] = [];
  api.streamQuery('问题', e => events.push(e));
  await waitFor(() => expect(events.at(-1)?.type).toBe('done'));
  expect(events).toEqual([{ type: 'delta', text: '回答' }, { type: 'done', mode: 'rag' }]);
});

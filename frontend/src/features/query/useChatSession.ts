import { useEffect, useRef, useState } from "react";
import { api } from "@/api/client";
import type { ChatMessage, QueryStreamEvent } from "@/types";

export interface RetrievalDebug {
  debug: Record<string, unknown>;
  relevance: number;
  count: number;
}

export interface SessionMessage extends ChatMessage {
  error?: string;
  notice?: string;
  mode?: "rag" | "chat" | "error" | "insufficient";
  models?: { answer?: string };
  retrieval?: RetrievalDebug;
}

function messageId() {
  return globalThis.crypto?.randomUUID?.() ?? `${Date.now()}-${Math.random()}`;
}

/** 服务端历史与本次会话按消息主键合并，失败、停止和保存失败的内容仍留在界面。 */
export function mergeChatMessages(history: ChatMessage[], local: SessionMessage[]): SessionMessage[] {
  const messages = new Map(history.map((msg, i) => [msg.id ?? `history-${i}`, msg]));
  for (const msg of local) messages.set(msg.id!, msg);
  const time = (msg: ChatMessage) => {
    const value = msg.created_at ?? msg.timestamp ?? "";
    return Date.parse(/Z$|[+-]\d{2}:?\d{2}$/.test(value) ? value : `${value}Z`) || 0;
  };
  return [...messages.values()].sort((a, b) => time(a) - time(b));
}

export function useChatSession(
  onSaved: () => void,
  options?: { sessionId?: string; knowledgeOnly?: boolean },
) {
  const [messages, setMessages] = useState<SessionMessage[]>([]);
  const [streaming, setStreaming] = useState(false);
  const optionsRef = useRef(options);
  optionsRef.current = options;
  const busyRef = useRef(false);
  const abortRef = useRef<(() => void) | null>(null);
  const activeRef = useRef<string | null>(null);
  const finishRef = useRef<(() => void) | null>(null);
  const savedRef = useRef(onSaved);
  savedRef.current = onSaved;

  useEffect(() => () => abortRef.current?.(), []);

  const send = (text: string) => {
    const question = text.trim();
    if (!question || busyRef.current) return false;
    const userId = messageId();
    const assistantId = messageId();
    const created_at = new Date().toISOString();
    busyRef.current = true;
    activeRef.current = assistantId;
    setStreaming(true);
    setMessages((prev) => [...prev,
      { id: userId, role: "user", content: question, created_at },
      { id: assistantId, role: "assistant", content: "", question, created_at },
    ]);
    let finished = false;
    const update = (change: (message: SessionMessage) => SessionMessage) =>
      setMessages((prev) => prev.map((msg) => msg.id === assistantId ? change(msg) : msg));
    const finish = () => {
      finished = true;
      busyRef.current = false;
      setStreaming(false);
      abortRef.current = null;
    };
    finishRef.current = finish;
    const onEvent = (event: QueryStreamEvent) => {
      if (finished) return;
      if (event.type === "sources") {
        update((msg) => ({ ...msg, sources: event.sources, models: event.models,
          retrieval: { debug: event.debug ?? {}, relevance: event.relevance, count: event.sources.length },
        }));
      } else if (event.type === "delta") {
        update((msg) => ({ ...msg, content: msg.content + event.text }));
      } else if (event.type === "error") {
        update((msg) => ({ ...msg, error: event.message }));
        finish();
      } else if (event.type === "done") {
        const ids = event.message_ids;
        update((msg) => ({ ...msg, mode: event.mode,
          error: event.mode === "error" ? "回答未完成，请重试" : msg.error,
          notice: event.history_saved === false && event.mode !== "error" ? "回答仅保留在当前页面，聊天历史保存失败，请复制需要的内容" : undefined,
        }));
        if (ids?.length === 2) {
          setMessages((prev) => prev.map((msg) => msg.id === userId ? { ...msg, id: ids[0] }
            : msg.id === assistantId ? { ...msg, id: ids[1] } : msg));
        }
        finish();
        if (event.history_saved) savedRef.current();
      }
    };
    abortRef.current = api.streamQuery(question, onEvent, undefined, {
      sessionId: optionsRef.current?.sessionId,
      knowledgeOnly: optionsRef.current?.knowledgeOnly,
    });
    return true;
  };

  const stop = () => {
    abortRef.current?.();
    finishRef.current?.();
    abortRef.current = null;
    busyRef.current = false;
    setStreaming(false);
    setMessages((prev) => prev.map((msg) => msg.id === activeRef.current
      ? { ...msg, notice: "已停止生成，收到的内容已保留" } : msg));
  };

  return { messages, streaming, send, stop, clear: () => setMessages([]) };
}

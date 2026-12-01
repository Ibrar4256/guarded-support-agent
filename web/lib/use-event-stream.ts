"use client";

import { useEffect } from "react";
import { useAuth } from "@clerk/nextjs";
import { useQueryClient } from "@tanstack/react-query";
import { API_BASE_URL, ApiError, parseErrorBody } from "@/lib/api";
import { readSSE } from "@/lib/sse";
import {
  appendConversationEvent,
  latestEventId,
  type ConversationCache,
  type ConversationEventKind,
} from "@/lib/conversation-cache";
import { queryKeys } from "@/lib/query-client";

const RECONNECT_DELAY_MS = 2_000;

function sleep(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    const timer = setTimeout(resolve, ms);
    signal.addEventListener("abort", () => {
      clearTimeout(timer);
      resolve();
    }, { once: true });
  });
}

/**
 * The resumable catch-up/live stream (ADR-031 Part 3, `GET /conversations/{id}/events`):
 * on mount, reads the conversation's whole history after whatever is already cached, then
 * keeps reading as the server appends new events — a reviewer's decision, an escalation, the
 * worker's refund outcome. The server cycles each connection after
 * `CHAT_STREAM_MAX_SECONDS`; this reconnects at once with the latest id. A genuine network
 * error backs off; a 403/404 (conversation gone or not this customer's) is not recoverable by
 * retrying, so the loop stops.
 */
export function useEventStream(conversationId: string): void {
  const { getToken } = useAuth();
  const queryClient = useQueryClient();

  useEffect(() => {
    const controller = new AbortController();
    let cancelled = false;

    async function connectOnce(): Promise<void> {
      const cached = queryClient.getQueryData<ConversationCache>(
        queryKeys.conversation(conversationId),
      );
      const token = await getToken();
      const response = await fetch(
        `${API_BASE_URL}/conversations/${conversationId}/events`,
        {
          headers: {
            ...(token ? { Authorization: `Bearer ${token}` } : {}),
            "Last-Event-ID": String(latestEventId(cached)),
          },
          signal: controller.signal,
        },
      );
      if (!response.ok) {
        const code = await parseErrorBody(response);
        throw new ApiError(response.status, code);
      }
      for await (const frame of readSSE(response)) {
        if (frame.id === undefined) {
          continue; // a keepalive comment
        }
        const payload = JSON.parse(frame.data) as Record<string, unknown>;
        appendConversationEvent(queryClient, conversationId, {
          id: frame.id,
          kind: frame.event as ConversationEventKind,
          payload,
        });
      }
    }

    async function loop(): Promise<void> {
      while (!cancelled) {
        try {
          await connectOnce();
        } catch (error) {
          if (controller.signal.aborted) {
            return;
          }
          if (error instanceof ApiError && (error.status === 403 || error.status === 404)) {
            return;
          }
          await sleep(RECONNECT_DELAY_MS, controller.signal);
        }
      }
    }

    void loop();
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [conversationId, getToken, queryClient]);
}

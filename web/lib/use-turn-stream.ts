"use client";

import { useCallback, useRef, useState } from "react";
import { useAuth } from "@clerk/nextjs";
import { useQueryClient } from "@tanstack/react-query";
import { API_BASE_URL, ApiError, parseErrorBody } from "@/lib/api";
import { readSSE } from "@/lib/sse";
import {
  appendConversationEvent,
  appendOptimisticMessage,
  type ConversationEventKind,
} from "@/lib/conversation-cache";

// The states the turn's own code reports while it runs (ADR-031 Part 1,
// agent/turn/progress.py's TurnProgress) — never model text, so nothing the model writes
// reaches the customer before the code has accepted it.
export type TurnStatus =
  | "started"
  | "thinking"
  | "looking_up_order"
  | "searching_kb"
  | "checking_refund";

interface TurnStreamState {
  sending: boolean;
  status: TurnStatus | null;
  error: string | null;
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

interface AttemptCallbacks {
  onStatus: (status: TurnStatus) => void;
  onEvent: (event: { id: number; kind: ConversationEventKind; payload: Record<string, unknown> }) => void;
}

// A plain function, not a hook: it recurses once on a 503 retry, which `useCallback`
// can't do cleanly (a memoized callback can't safely call itself before the memo updates).
async function attemptSend(
  conversationId: string,
  text: string,
  token: string | null,
  callbacks: AttemptCallbacks,
  isRetry: boolean,
): Promise<boolean> {
  const response = await fetch(`${API_BASE_URL}/conversations/${conversationId}/messages`, {
    method: "POST",
    headers: {
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      "Content-Type": "application/json",
    },
    body: JSON.stringify({ text }),
  });
  if (!response.ok) {
    const code = await parseErrorBody(response);
    const retryAfter = response.headers.get("Retry-After");
    const error = new ApiError(response.status, code, retryAfter ? Number(retryAfter) : undefined);
    if (error.status === 503 && !isRetry) {
      await sleep((error.retryAfterSeconds ?? 1) * 1_000);
      return attemptSend(conversationId, text, token, callbacks, true);
    }
    throw error;
  }
  let stored = false;
  for await (const frame of readSSE(response)) {
    if (frame.event === "status") {
      callbacks.onStatus(JSON.parse(frame.data).state as TurnStatus);
    } else if (frame.event === "done") {
      stored = (JSON.parse(frame.data) as { stored: boolean }).stored;
    } else if (frame.id !== undefined) {
      callbacks.onEvent({
        id: frame.id,
        kind: frame.event as ConversationEventKind,
        payload: JSON.parse(frame.data) as Record<string, unknown>,
      });
    }
  }
  return stored;
}

function errorMessage(error: ApiError): string {
  switch (error.code) {
    case "rate":
    case "daily":
    case "demo_budget":
      return error.retryAfterSeconds
        ? `Too many messages — try again in ${error.retryAfterSeconds}s.`
        : "Too many messages — try again shortly.";
    case "reply_in_progress":
      return "A reply is already in progress.";
    case "message_empty":
      return "Message can't be empty.";
    case "message_too_long":
      return "That message is too long.";
    case "not_found":
      return "This conversation isn't available.";
    case "try_again":
      return "The server is busy — try again.";
    default:
      return "Something went wrong. Try again.";
  }
}

/**
 * Sends one customer message and streams its turn (ADR-031 Parts 1-2,
 * `POST /conversations/{id}/messages`). `status` is local, transient UI state, not cache: it
 * is the turn's own progress while this one connection is open, not server state (ADR-031:
 * "lost on a drop, which costs nothing"). The durable events the turn stores (`reply`,
 * `pending_review`) merge into the same conversation cache lib/use-event-stream.ts reads, so
 * the reply appears immediately instead of waiting for the next poll.
 *
 * A 503 `try_again` happens before the turn's start transaction commits (a lock timeout), so
 * nothing was saved yet and it's safe to retry once automatically, after its `Retry-After`.
 * Every other failure is surfaced, never retried — re-posting would create a second message.
 */
export function useTurnStream(conversationId: string) {
  const { getToken } = useAuth();
  const queryClient = useQueryClient();
  const [state, setState] = useState<TurnStreamState>({
    sending: false,
    status: null,
    error: null,
  });
  const sendingRef = useRef(false);

  const sendMessage = useCallback(
    async (text: string): Promise<void> => {
      if (sendingRef.current) {
        return; // one turn at a time; the API would 409 anyway
      }
      sendingRef.current = true;
      setState({ sending: true, status: null, error: null });
      appendOptimisticMessage(queryClient, conversationId, text);
      try {
        const token = await getToken();
        const stored = await attemptSend(conversationId, text, token, {
          onStatus: (status) => setState((previous) => ({ ...previous, status })),
          onEvent: (event) => appendConversationEvent(queryClient, conversationId, event),
        }, false);
        setState({
          sending: false,
          status: null,
          error: stored ? null : "The agent couldn't finish that — try again.",
        });
      } catch (error) {
        const message =
          error instanceof ApiError ? errorMessage(error) : "Something went wrong. Try again.";
        setState({ sending: false, status: null, error: message });
      } finally {
        sendingRef.current = false;
      }
    },
    [conversationId, getToken, queryClient],
  );

  return { ...state, sendMessage };
}

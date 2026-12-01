import type { QueryClient } from "@tanstack/react-query";
import { queryKeys } from "@/lib/query-client";

// What `customer_view` (services/agent/src/agent/api/projection.py) lets a customer see of
// a stored event: both chat-stream endpoints (ADR-031 Parts 2 and 3) emit the same shape, so
// one cache and one merge function serve both lib/use-turn-stream.ts and
// lib/use-event-stream.ts (ADR-032 Part 2 addendum, Option A).
export type ConversationEventKind =
  | "customer_message"
  | "reply"
  | "pending_review"
  | "escalated";

export interface ConversationEvent {
  id: number;
  kind: ConversationEventKind;
  payload: Record<string, unknown>;
}

export interface ConversationCache {
  events: ConversationEvent[];
}

export const EMPTY_CONVERSATION: ConversationCache = { events: [] };

function textOf(payload: Record<string, unknown>): string | undefined {
  return typeof payload.text === "string" ? payload.text : undefined;
}

/**
 * Merges one durable event into the conversation's cache, oldest first, by event id.
 *
 * A customer's own message never comes back from the turn stream (ADR-031: `OUTCOME_KINDS`
 * excludes `customer_message`), so the composer renders it as an optimistic placeholder with
 * a negative id (`appendOptimisticMessage`) before the real one — with its real id — arrives
 * from the resumable event stream a couple of seconds later. The first `customer_message`
 * with matching text replaces that placeholder in place instead of appending a duplicate.
 */
export function appendConversationEvent(
  queryClient: QueryClient,
  conversationId: string,
  event: ConversationEvent,
): void {
  queryClient.setQueryData<ConversationCache>(
    queryKeys.conversation(conversationId),
    (previous) => {
      const events = previous?.events ?? [];
      if (events.some((existing) => existing.id === event.id)) {
        return previous ?? { events };
      }
      const placeholderIndex =
        event.kind === "customer_message"
          ? events.findIndex(
              (existing) =>
                existing.id < 0 &&
                existing.kind === "customer_message" &&
                textOf(existing.payload) === textOf(event.payload),
            )
          : -1;
      const next =
        placeholderIndex === -1
          ? [...events, event]
          : events.map((existing, index) =>
              index === placeholderIndex ? event : existing,
            );
      next.sort((a, b) => a.id - b.id);
      return { events: next };
    },
  );
}

export function appendOptimisticMessage(
  queryClient: QueryClient,
  conversationId: string,
  text: string,
): void {
  appendConversationEvent(queryClient, conversationId, {
    id: -Date.now(),
    kind: "customer_message",
    payload: { text },
  });
}

export function latestEventId(cache: ConversationCache | undefined): number {
  const events = cache?.events ?? [];
  const realIds = events.map((event) => event.id).filter((id) => id > 0);
  return realIds.length === 0 ? 0 : Math.max(...realIds);
}

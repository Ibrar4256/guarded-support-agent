"use client";

import { useEffect, useRef } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { cn } from "@/lib/utils";
import { queryKeys } from "@/lib/query-client";
import { useEventStream } from "@/lib/use-event-stream";
import { useTurnStream, type TurnStatus } from "@/lib/use-turn-stream";
import {
  EMPTY_CONVERSATION,
  type ConversationCache,
  type ConversationEvent,
} from "@/lib/conversation-cache";
import { StatusBadge, type ReplyStatus } from "@/components/status-badge";
import { Composer } from "@/components/chat/composer";

// Body copy for a template-only reply (ADR-031: processing/awaiting_review/needs_person/
// try_again/rephrase from the turn itself; refund_issued/review_declined/not_confirmed from
// the worker, once a review is decided — core/replies.py's ReplyTemplate).
const TEMPLATE_TEXT: Record<ReplyStatus, (payload: Record<string, unknown>) => string | null> = {
  processing: () => "Your refund is being processed.",
  awaiting_review: () => "This is being reviewed by a person before it goes through.",
  needs_person: () => "This needs a person to help — it's been flagged for review.",
  try_again: () => "That took too long — please try again.",
  rephrase: () => "Could you rephrase that?",
  review_declined: () => "This refund request was declined after review.",
  not_confirmed: () =>
    "We couldn't confirm that refund went through — a person will follow up.",
  refund_issued: (payload) => {
    const amount = formatAmount(payload.amount_minor, payload.currency);
    const order = typeof payload.order_id === "string" ? payload.order_id : undefined;
    return amount && order
      ? `Your refund of ${amount} for order ${order} has been issued.`
      : "Your refund has been issued.";
  },
  escalated: () => null,
};

const STATUS_COPY: Record<TurnStatus, string> = {
  started: "Working on it…",
  thinking: "Thinking…",
  looking_up_order: "Looking up the order…",
  searching_kb: "Searching the help centre…",
  checking_refund: "Checking the refund…",
};

function formatAmount(amountMinor: unknown, currency: unknown): string | undefined {
  if (typeof amountMinor !== "number" || typeof currency !== "string") {
    return undefined;
  }
  try {
    return new Intl.NumberFormat(undefined, { style: "currency", currency }).format(
      amountMinor / 100,
    );
  } catch {
    return undefined;
  }
}

function isReplyStatus(value: string): value is ReplyStatus {
  return value in TEMPLATE_TEXT;
}

function templateStatus(payload: Record<string, unknown>): ReplyStatus | null {
  const template = typeof payload.template === "string" ? payload.template : null;
  return template !== null && isReplyStatus(template) ? template : null;
}

function templateCopy(payload: Record<string, unknown>): string | null {
  const status = templateStatus(payload);
  return status === null ? null : TEMPLATE_TEXT[status](payload);
}

function Bubble({ align, children }: { align: "start" | "end"; children: React.ReactNode }) {
  return (
    <p
      className={cn(
        "max-w-md rounded-2xl px-4 py-2.5 text-sm leading-relaxed",
        align === "end" ? "bg-primary text-primary-foreground" : "bg-muted",
      )}
    >
      {children}
    </p>
  );
}

function TranscriptItem({ event }: { event: ConversationEvent }) {
  switch (event.kind) {
    case "customer_message": {
      const text = typeof event.payload.text === "string" ? event.payload.text : "";
      return (
        <li className={cn("flex justify-end", event.id < 0 && "opacity-60")}>
          <Bubble align="end">{text}</Bubble>
        </li>
      );
    }
    case "pending_review":
      return (
        <li className="text-muted-foreground text-sm">Waiting for reviewer approval.</li>
      );
    case "reply": {
      const text = typeof event.payload.text === "string" ? event.payload.text : null;
      if (text !== null) {
        return (
          <li className="flex justify-start">
            <Bubble align="start">{text}</Bubble>
          </li>
        );
      }
      const status = templateStatus(event.payload);
      const copy = templateCopy(event.payload);
      return (
        <li className="flex flex-col items-start gap-1">
          {status && <StatusBadge status={status} />}
          {copy && <Bubble align="start">{copy}</Bubble>}
        </li>
      );
    }
    case "escalated": {
      const copy = templateCopy(event.payload);
      return (
        <li className="flex flex-col items-start gap-1">
          <StatusBadge status="escalated" />
          {copy && <Bubble align="start">{copy}</Bubble>}
        </li>
      );
    }
    default:
      return null;
  }
}

export function ConversationView({ conversationId }: { conversationId: string }) {
  useEventStream(conversationId);
  const queryClient = useQueryClient();
  // A plain, always-enabled query: its queryFn only ever reads back whatever the stream
  // hooks already pushed via setQueryData, never fetches over the network. staleTime:
  // Infinity means that first read never actually runs once initialData seeds the cache.
  // (Not `enabled: false` with a throwing queryFn — that relied on a disabled observer
  // still re-rendering on an external cache push, which isn't worth leaving as a question
  // mark for something this visible: the customer's own message appearing on send.)
  const { data } = useQuery<ConversationCache>({
    queryKey: queryKeys.conversation(conversationId),
    queryFn: () =>
      queryClient.getQueryData<ConversationCache>(queryKeys.conversation(conversationId)) ??
      EMPTY_CONVERSATION,
    initialData: EMPTY_CONVERSATION,
    staleTime: Infinity,
  });
  const turn = useTurnStream(conversationId);
  const bottomRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [data.events.length, turn.status]);

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <ol className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto p-4 sm:p-6">
        {data.events.length === 0 && (
          <li className="text-muted-foreground flex flex-1 items-center justify-center text-sm">
            Send a message to get started.
          </li>
        )}
        {data.events.map((event) => (
          <TranscriptItem key={event.id} event={event} />
        ))}
        <div ref={bottomRef} />
      </ol>
      <div className="flex flex-col gap-2 border-t p-4 sm:p-6">
        {turn.status && <p className="text-muted-foreground text-sm">{STATUS_COPY[turn.status]}</p>}
        {turn.error && <p className="text-destructive text-sm">{turn.error}</p>}
        <Composer disabled={turn.sending} onSend={turn.sendMessage} />
      </div>
    </div>
  );
}

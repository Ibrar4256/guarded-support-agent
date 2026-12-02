# web

The chat UI for the Guarded Support Agent: the customer's chat and the reviewer's console.
Design: [`docs/adr/032-chat-ui.md`](../docs/adr/032-chat-ui.md). Talks to the chat API
described in [`docs/adr/031-chat-api.md`](../docs/adr/031-chat-api.md).

## Setup

1. Copy `.env.example` to `.env.local`.
2. Create a Clerk application (free tier) and copy its publishable/secret keys in.
3. Point `NEXT_PUBLIC_AGENT_API_URL` at a running agent API (`services/agent`).
4. `npm install && npm run dev`.

## Status

Scaffolded, not feature-complete: the conversation transcript's live streaming
(`lib/use-turn-stream.ts`, `lib/use-event-stream.ts`) isn't built yet — see ADR-032.

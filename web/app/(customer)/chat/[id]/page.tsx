import { auth } from "@clerk/nextjs/server";
import { notFound } from "next/navigation";

export default async function ConversationPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = await params;
  const { userId } = await auth();
  if (!userId) {
    notFound();
  }

  // The transcript and composer need lib/use-event-stream.ts and
  // lib/use-turn-stream.ts (ADR-032 Part 2), built in the next slice: a
  // conversation's history comes only from the resumable SSE event stream
  // (ADR-031), so there is no plain JSON fetch to seed this page with yet.
  return (
    <main className="mx-auto flex max-w-2xl flex-1 flex-col gap-4 p-6">
      <h1 className="text-xl font-semibold">Conversation {id}</h1>
      <p className="text-muted-foreground text-sm">
        The transcript and message composer aren&apos;t wired up yet.
      </p>
    </main>
  );
}

import { auth } from "@clerk/nextjs/server";
import { notFound } from "next/navigation";
import { ConversationView } from "@/components/chat/conversation-view";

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

  // A conversation's history comes only from the resumable SSE event stream
  // (ADR-031), so there is no plain JSON fetch to seed this page with — the
  // Client Component below owns both live channels (ADR-032 Part 1).
  return (
    <main className="mx-auto flex w-full max-w-2xl flex-1 flex-col gap-4 p-6">
      <ConversationView conversationId={id} />
    </main>
  );
}

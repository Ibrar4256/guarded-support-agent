import Link from "next/link";
import { ArrowLeft } from "lucide-react";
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
    <main className="mx-auto flex min-h-0 w-full max-w-3xl flex-1 flex-col gap-3 p-4 sm:p-6">
      <Link
        href="/chat"
        className="text-muted-foreground hover:text-foreground flex w-fit items-center gap-1.5 text-sm"
      >
        <ArrowLeft className="size-4" />
        Your conversations
      </Link>
      <div className="bg-card flex min-h-0 flex-1 flex-col overflow-hidden rounded-xl border shadow-sm">
        <ConversationView conversationId={id} />
      </div>
    </main>
  );
}

import Link from "next/link";
import { MessageCircle } from "lucide-react";
import { auth } from "@clerk/nextjs/server";
import { apiFetch } from "@/lib/api";
import { relativeTime } from "@/lib/relative-time";
import { previewText } from "@/lib/event-preview";
import { NewConversationButton } from "@/components/chat/new-conversation-button";

type Conversation = {
  id: string;
  created_at: string;
  preview: ({ kind: string } & Record<string, unknown>) | null;
};

export default async function ChatListPage() {
  const { getToken } = await auth();
  const token = await getToken();
  const { conversations } = await apiFetch<{ conversations: Conversation[] }>(
    "/conversations",
    token,
  );

  return (
    <main className="mx-auto flex w-full max-w-2xl flex-1 flex-col gap-4 p-6">
      <div className="flex items-center justify-between">
        <h1 className="text-xl font-semibold">Your conversations</h1>
        <NewConversationButton />
      </div>
      {conversations.length === 0 ? (
        <div className="flex flex-1 flex-col items-center justify-center gap-3 rounded-lg border border-dashed py-16 text-center">
          <MessageCircle className="text-muted-foreground size-8" />
          <p className="text-muted-foreground text-sm">
            No conversations yet. Start one to talk to the support agent.
          </p>
        </div>
      ) : (
        <ul className="flex flex-col gap-2">
          {conversations.map((conversation, index) => (
            <li key={conversation.id}>
              <Link
                href={`/chat/${conversation.id}`}
                className="group flex items-center gap-3 rounded-lg border p-3 transition-colors hover:border-foreground/20 hover:bg-muted"
              >
                <div className="bg-muted text-muted-foreground flex size-9 shrink-0 items-center justify-center rounded-full group-hover:bg-background">
                  <MessageCircle className="size-4" />
                </div>
                <div className="flex min-w-0 flex-1 flex-col">
                  <span className="truncate font-medium">
                    {previewText(conversation.preview)}
                  </span>
                  <span className="text-muted-foreground text-xs">
                    Conversation {conversations.length - index}
                  </span>
                </div>
                <span className="text-muted-foreground shrink-0 text-xs">
                  {relativeTime(conversation.created_at)}
                </span>
              </Link>
            </li>
          ))}
        </ul>
      )}
    </main>
  );
}

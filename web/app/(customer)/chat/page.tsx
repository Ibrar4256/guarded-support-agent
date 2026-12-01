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
    <main className="mx-auto flex w-full max-w-3xl flex-1 flex-col gap-4 p-4 sm:p-6">
      <div className="flex items-center justify-between">
        <h1 className="text-xl font-semibold">Your conversations</h1>
        <NewConversationButton />
      </div>
      {conversations.length === 0 ? (
        <div className="bg-card flex flex-1 flex-col items-center justify-center gap-3 rounded-xl border py-16 text-center shadow-sm">
          <MessageCircle className="text-muted-foreground size-8" />
          <p className="text-muted-foreground text-sm">
            No conversations yet. Start one to talk to the support agent.
          </p>
        </div>
      ) : (
        <div className="bg-card flex-1 overflow-hidden rounded-xl border shadow-sm">
          <ul className="divide-y">
            {conversations.map((conversation, index) => (
              <li key={conversation.id}>
                <Link
                  href={`/chat/${conversation.id}`}
                  className="hover:bg-muted/60 flex items-center gap-3 p-4 transition-colors"
                >
                  <div className="bg-muted text-muted-foreground flex size-9 shrink-0 items-center justify-center rounded-full">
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
        </div>
      )}
    </main>
  );
}

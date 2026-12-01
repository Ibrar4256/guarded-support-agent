import Link from "next/link";
import { auth } from "@clerk/nextjs/server";
import { apiFetch } from "@/lib/api";
import { NewConversationButton } from "@/components/chat/new-conversation-button";

type Conversation = { id: string; created_at: string };

export default async function ChatListPage() {
  const { getToken } = await auth();
  const token = await getToken();
  const { conversations } = await apiFetch<{ conversations: Conversation[] }>(
    "/conversations",
    token,
  );

  return (
    <main className="mx-auto flex max-w-2xl flex-1 flex-col gap-4 p-6">
      <div className="flex items-center justify-between">
        <h1 className="text-xl font-semibold">Your conversations</h1>
        <NewConversationButton />
      </div>
      {conversations.length === 0 ? (
        <p className="text-muted-foreground text-sm">
          No conversations yet. Start one to talk to the support agent.
        </p>
      ) : (
        <ul className="flex flex-col gap-2">
          {conversations.map((conversation) => (
            <li key={conversation.id}>
              <Link
                href={`/chat/${conversation.id}`}
                className="block rounded-md border p-3 hover:bg-muted"
              >
                <div>{conversation.id}</div>
                <div className="text-muted-foreground text-xs">
                  {new Date(conversation.created_at).toLocaleString()}
                </div>
              </Link>
            </li>
          ))}
        </ul>
      )}
    </main>
  );
}

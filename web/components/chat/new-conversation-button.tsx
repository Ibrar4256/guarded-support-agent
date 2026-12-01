"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { useAuth } from "@clerk/nextjs";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { apiFetch } from "@/lib/api";

export function NewConversationButton() {
  const { getToken } = useAuth();
  const router = useRouter();
  const [pending, setPending] = useState(false);

  async function start() {
    setPending(true);
    try {
      const token = await getToken();
      const { id } = await apiFetch<{ id: string }>("/conversations", token, {
        method: "POST",
      });
      router.push(`/chat/${id}`);
    } catch {
      toast.error("Couldn't start a conversation. Try again.");
    } finally {
      setPending(false);
    }
  }

  return (
    <Button onClick={start} disabled={pending}>
      Start a conversation
    </Button>
  );
}

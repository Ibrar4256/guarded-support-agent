"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { useAuth } from "@clerk/nextjs";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { apiFetch, ApiError } from "@/lib/api";

// ADR-034: resolving records that a person handled the escalation out of band and releases
// the customer from R18's "everything goes to review". It tells the customer nothing and
// refunds nothing.
export function ResolveEscalation({ runId }: { runId: string }) {
  const { getToken } = useAuth();
  const router = useRouter();
  const [open, setOpen] = useState(false);
  const [note, setNote] = useState("");
  const [pending, setPending] = useState(false);

  async function resolve() {
    setPending(true);
    try {
      const token = await getToken();
      await apiFetch(`/escalations/${runId}/resolve`, token, {
        method: "POST",
        body: JSON.stringify({ note }),
      });
      toast.success("Escalation resolved.");
      setOpen(false);
      setNote("");
    } catch (error) {
      // 404: already resolved by someone else, or no longer resolvable. Either way the
      // refreshed list below is the truth.
      if (error instanceof ApiError && error.status === 404) {
        toast.error("This escalation is no longer open.");
        setOpen(false);
      } else {
        toast.error("Something went wrong. Try again.");
      }
    } finally {
      setPending(false);
      router.refresh();
    }
  }

  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger render={<Button size="sm" variant="outline" disabled={pending} />}>
        Resolve
      </DialogTrigger>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Resolve this escalation</DialogTitle>
          <DialogDescription>
            Confirm a person has handled it. The customer&apos;s next refund request is then
            judged by policy again instead of always going to review. The note is kept for the
            audit log and never shown to the customer.
          </DialogDescription>
        </DialogHeader>
        <Textarea
          value={note}
          onChange={(event) => setNote(event.target.value)}
          placeholder="What was done?"
        />
        <DialogFooter>
          <Button disabled={pending || note.trim().length === 0} onClick={resolve}>
            Resolve
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

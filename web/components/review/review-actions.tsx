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

export function ReviewActions({
  runId,
  reviewHash,
  reviewRevision,
}: {
  runId: string;
  reviewHash: string | null;
  reviewRevision: number;
}) {
  const { getToken } = useAuth();
  const router = useRouter();
  const [declineOpen, setDeclineOpen] = useState(false);
  const [reason, setReason] = useState("");
  const [pending, setPending] = useState(false);

  async function submit(path: string, body: Record<string, unknown>) {
    setPending(true);
    try {
      const token = await getToken();
      await apiFetch(path, token, {
        method: "POST",
        body: JSON.stringify(body),
      });
      toast.success("Done.");
      // A resolved review's detail page 404s by design (ADR-009/020: "no longer awaiting
      // approval" answers the same as "missing") - refreshing in place would just hit that,
      // so go back to the queue instead, where it's correctly gone.
      router.push("/review");
      router.refresh();
    } catch (error) {
      if (error instanceof ApiError && error.status === 409) {
        toast.error("This review changed — reloading.");
        router.refresh();
      } else {
        toast.error("Something went wrong. Try again.");
      }
    } finally {
      setPending(false);
      setDeclineOpen(false);
    }
  }

  return (
    <div className="flex gap-2">
      <Button
        disabled={pending || reviewHash === null}
        onClick={() =>
          submit(`/reviews/${runId}/approve`, {
            review_hash: reviewHash,
            review_revision: reviewRevision,
          })
        }
      >
        Approve
      </Button>
      <Dialog open={declineOpen} onOpenChange={setDeclineOpen}>
        <DialogTrigger render={<Button variant="outline" disabled={pending} />}>
          Decline
        </DialogTrigger>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Decline this refund</DialogTitle>
            <DialogDescription>
              The reason is kept for the audit log; it is never shown back to the
              customer.
            </DialogDescription>
          </DialogHeader>
          <Textarea
            value={reason}
            onChange={(event) => setReason(event.target.value)}
            placeholder="Why does this not qualify?"
          />
          <DialogFooter>
            <Button
              variant="destructive"
              disabled={pending || reason.trim().length === 0}
              onClick={() =>
                submit(`/reviews/${runId}/decline`, {
                  reason,
                  review_revision: reviewRevision,
                })
              }
            >
              Decline
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

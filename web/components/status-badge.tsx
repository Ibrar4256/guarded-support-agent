import { Badge } from "@/components/ui/badge";
import { cn } from "@/lib/utils";

// The reply templates and run-status language the chat API actually sends
// (ADR-022, ADR-031): never invent a status the backend doesn't use.
export type ReplyStatus =
  | "processing"
  | "awaiting_review"
  | "needs_person"
  | "try_again"
  | "rephrase"
  | "escalated";

const LABEL: Record<ReplyStatus, string> = {
  processing: "Working on it",
  awaiting_review: "Pending review",
  needs_person: "Needs a person",
  try_again: "Try again",
  rephrase: "Rephrase",
  escalated: "Escalated",
};

const CLASSNAME: Record<ReplyStatus, string> = {
  processing: "bg-blue-100 text-blue-800 dark:bg-blue-900 dark:text-blue-100",
  awaiting_review:
    "bg-amber-100 text-amber-800 dark:bg-amber-900 dark:text-amber-100",
  needs_person:
    "bg-purple-100 text-purple-800 dark:bg-purple-900 dark:text-purple-100",
  try_again: "bg-gray-100 text-gray-800 dark:bg-gray-800 dark:text-gray-100",
  rephrase: "bg-gray-100 text-gray-800 dark:bg-gray-800 dark:text-gray-100",
  escalated: "bg-red-100 text-red-800 dark:bg-red-900 dark:text-red-100",
};

export function StatusBadge({ status }: { status: ReplyStatus }) {
  return (
    <Badge variant="outline" className={cn("border-transparent", CLASSNAME[status])}>
      {LABEL[status]}
    </Badge>
  );
}

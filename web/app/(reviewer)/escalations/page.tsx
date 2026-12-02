import Link from "next/link";
import { CircleCheck } from "lucide-react";
import { auth } from "@clerk/nextjs/server";
import { apiFetch } from "@/lib/api";
import { relativeTime } from "@/lib/relative-time";
import { ResolveEscalation } from "@/components/review/resolve-escalation";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";

// GET /escalations (ADR-034): unresolved runs no one is working on, oldest first. The reason
// is an internal code: reviewers may see it, customers never do (ADR-009 non-disclosure).
type OpenEscalation = {
  run_id: string;
  customer: string;
  status: string;
  reason: string | null;
  flagged_at: string;
  order_id: string | null;
  amount_minor: number | null;
  currency: string | null;
};

function amount(item: OpenEscalation): string {
  if (item.amount_minor === null || item.currency === null) {
    return "—";
  }
  return `${(item.amount_minor / 100).toFixed(2)} ${item.currency}`;
}

export default async function EscalationsPage() {
  const { getToken } = await auth();
  const token = await getToken();
  const { escalations } = await apiFetch<{ escalations: OpenEscalation[] }>(
    "/escalations",
    token,
  );

  return (
    <main className="mx-auto flex w-full max-w-4xl flex-1 flex-col gap-4 p-4 sm:p-6">
      <div className="flex flex-col gap-1">
        <h1 className="text-xl font-semibold">
          Open escalations
          {escalations.length > 0 && (
            <span className="text-muted-foreground ml-2 text-base font-normal">
              ({escalations.length})
            </span>
          )}
        </h1>
        <p className="text-muted-foreground text-sm">
          Until an escalation is resolved, every refund that customer asks for goes to review.
        </p>
      </div>
      {escalations.length === 0 ? (
        <div className="bg-card flex flex-1 flex-col items-center justify-center gap-3 rounded-xl border py-16 text-center shadow-sm">
          <CircleCheck className="text-muted-foreground size-8" />
          <p className="text-muted-foreground text-sm">No open escalations.</p>
        </div>
      ) : (
        <div className="bg-card overflow-x-auto rounded-xl border shadow-sm">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Customer</TableHead>
                <TableHead>Reason</TableHead>
                <TableHead>Order</TableHead>
                <TableHead>Amount</TableHead>
                <TableHead>Flagged</TableHead>
                <TableHead className="w-24" />
              </TableRow>
            </TableHeader>
            <TableBody>
              {escalations.map((item) => (
                <TableRow key={item.run_id}>
                  <TableCell className="max-w-40 truncate" title={item.customer}>
                    {item.customer}
                  </TableCell>
                  <TableCell>
                    <Link href={`/runs/${item.run_id}`} className="hover:underline" title="Run trace">
                      <code className="text-xs">{item.reason ?? "c01_flag"}</code>
                    </Link>
                  </TableCell>
                  <TableCell>{item.order_id ?? "—"}</TableCell>
                  <TableCell>{amount(item)}</TableCell>
                  <TableCell>
                    <span title={new Date(item.flagged_at).toLocaleString()}>
                      {relativeTime(item.flagged_at)}
                    </span>
                  </TableCell>
                  <TableCell>
                    <ResolveEscalation runId={item.run_id} />
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      )}
    </main>
  );
}

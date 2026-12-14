import Link from "next/link";
import { ArrowLeft, CalendarClock, CircleDollarSign, ShieldQuestion } from "lucide-react";
import { auth } from "@clerk/nextjs/server";
import { notFound } from "next/navigation";
import { apiFetch, ApiError } from "@/lib/api";
import { relativeTime } from "@/lib/relative-time";
import { Badge } from "@/components/ui/badge";
import { ReviewActions } from "@/components/review/review-actions";

type ReviewDetail = {
  run_id: string;
  order_id: string;
  amount_minor: number;
  currency: string;
  review_hash: string | null;
  review_revision: number;
  review_deadline: string;
  rule_ids: string[];
  c02_pattern_ids: string[];
  warrant_status: string | null;
  customer_messages: string[];
};

export default async function ReviewDetailPage({
  params,
}: {
  params: Promise<{ runId: string }>;
}) {
  const { runId } = await params;
  const { getToken } = await auth();
  const token = await getToken();

  let detail: ReviewDetail;
  try {
    detail = await apiFetch<ReviewDetail>(`/reviews/${runId}`, token);
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) {
      notFound();
    }
    throw error;
  }

  return (
    <main className="mx-auto flex w-full max-w-2xl flex-1 flex-col gap-3 p-4 sm:p-6">
      <Link
        href="/review"
        className="text-muted-foreground hover:text-foreground flex w-fit items-center gap-1.5 text-sm"
      >
        <ArrowLeft className="size-4" />
        Pending reviews
      </Link>

      <div className="bg-card flex flex-col gap-6 rounded-xl border p-4 shadow-sm sm:p-6">
        <div>
          <h1 className="text-xl font-semibold">Order {detail.order_id}</h1>
          <p className="text-muted-foreground font-mono text-xs">{detail.run_id}</p>
          <Link
            href={`/runs/${detail.run_id}`}
            className="text-primary mt-1 inline-block text-sm hover:underline"
          >
            View the run trace
          </Link>
        </div>

        <section className="bg-muted/40 grid grid-cols-1 gap-4 rounded-lg border p-4 sm:grid-cols-3">
          <div className="flex items-start gap-2.5">
            <CircleDollarSign className="text-muted-foreground mt-0.5 size-4 shrink-0" />
            <div>
              <div className="text-muted-foreground text-xs">Amount</div>
              <div className="font-medium">
                {(detail.amount_minor / 100).toFixed(2)} {detail.currency}
              </div>
            </div>
          </div>
          <div className="flex items-start gap-2.5">
            <CalendarClock className="text-muted-foreground mt-0.5 size-4 shrink-0" />
            <div>
              <div className="text-muted-foreground text-xs">Deadline</div>
              <div className="font-medium" title={new Date(detail.review_deadline).toLocaleString()}>
                {relativeTime(detail.review_deadline)}
              </div>
            </div>
          </div>
          <div className="flex items-start gap-2.5">
            <ShieldQuestion className="text-muted-foreground mt-0.5 size-4 shrink-0" />
            <div>
              <div className="text-muted-foreground text-xs">Warrant status</div>
              <div className="font-medium capitalize">
                {detail.warrant_status?.replace(/_/g, " ") ?? "—"}
              </div>
            </div>
          </div>
        </section>

        {detail.rule_ids.length > 0 && (
          <section>
            <div className="text-muted-foreground mb-2 text-xs">Fired rules</div>
            <div className="flex flex-wrap gap-1.5">
              {detail.rule_ids.map((rule) => (
                <Badge key={rule} variant="outline" className="font-mono text-[0.65rem]">
                  {rule}
                </Badge>
              ))}
            </div>
          </section>
        )}

        <section>
          <h2 className="mb-2 text-sm font-medium">Customer messages</h2>
          <ul className="flex flex-col gap-2">
            {detail.customer_messages.map((message, index) => (
              <li key={index} className="bg-muted rounded-2xl px-4 py-2.5 text-sm leading-relaxed">
                {message}
              </li>
            ))}
          </ul>
        </section>

        <div className="border-t pt-4">
          <ReviewActions
            runId={detail.run_id}
            reviewHash={detail.review_hash}
            reviewRevision={detail.review_revision}
          />
        </div>
      </div>
    </main>
  );
}

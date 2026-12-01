import Link from "next/link";
import { ArrowLeft } from "lucide-react";
import { auth } from "@clerk/nextjs/server";
import { notFound } from "next/navigation";
import { apiFetch, ApiError } from "@/lib/api";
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
    <main className="mx-auto flex w-full max-w-2xl flex-1 flex-col gap-6 p-6">
      <Link
        href="/review"
        className="text-muted-foreground hover:text-foreground flex w-fit items-center gap-1.5 text-sm"
      >
        <ArrowLeft className="size-4" />
        Pending reviews
      </Link>

      <div>
        <h1 className="text-xl font-semibold">Order {detail.order_id}</h1>
        <p className="text-muted-foreground font-mono text-xs">{detail.run_id}</p>
      </div>

      <section className="grid grid-cols-2 gap-4 rounded-lg border p-4 sm:grid-cols-4">
        <div>
          <div className="text-muted-foreground text-xs">Amount</div>
          <div className="font-medium">
            {(detail.amount_minor / 100).toFixed(2)} {detail.currency}
          </div>
        </div>
        <div>
          <div className="text-muted-foreground text-xs">Deadline</div>
          <div className="font-medium">{new Date(detail.review_deadline).toLocaleString()}</div>
        </div>
        <div>
          <div className="text-muted-foreground text-xs">Warrant status</div>
          <div className="font-medium">{detail.warrant_status ?? "—"}</div>
        </div>
        <div>
          <div className="text-muted-foreground mb-1 text-xs">Fired rules</div>
          <div className="flex flex-wrap gap-1">
            {detail.rule_ids.length === 0 ? (
              <span className="font-medium">—</span>
            ) : (
              detail.rule_ids.map((rule) => (
                <Badge key={rule} variant="outline" className="font-mono text-[0.65rem]">
                  {rule}
                </Badge>
              ))
            )}
          </div>
        </div>
      </section>

      <section>
        <h2 className="mb-2 text-sm font-medium">Customer messages</h2>
        <ul className="flex flex-col gap-2">
          {detail.customer_messages.map((message, index) => (
            <li key={index} className="bg-muted rounded-lg p-3 text-sm">
              {message}
            </li>
          ))}
        </ul>
      </section>

      <ReviewActions
        runId={detail.run_id}
        reviewHash={detail.review_hash}
        reviewRevision={detail.review_revision}
      />
    </main>
  );
}

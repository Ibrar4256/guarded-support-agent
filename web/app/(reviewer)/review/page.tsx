import Link from "next/link";
import { ChevronRight, ClipboardCheck } from "lucide-react";
import { auth } from "@clerk/nextjs/server";
import { apiFetch } from "@/lib/api";
import { relativeTime } from "@/lib/relative-time";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";

type PendingReview = {
  run_id: string;
  order_id: string;
  amount_minor: number;
  currency: string;
  review_deadline: string;
};

export default async function ReviewQueuePage() {
  const { getToken } = await auth();
  const token = await getToken();
  const { reviews } = await apiFetch<{ reviews: PendingReview[] }>("/reviews", token);

  return (
    <main className="mx-auto flex w-full max-w-3xl flex-1 flex-col gap-4 p-4 sm:p-6">
      <h1 className="text-xl font-semibold">
        Pending reviews
        {reviews.length > 0 && (
          <span className="text-muted-foreground ml-2 text-base font-normal">
            ({reviews.length})
          </span>
        )}
      </h1>
      {reviews.length === 0 ? (
        <div className="bg-card flex flex-1 flex-col items-center justify-center gap-3 rounded-xl border py-16 text-center shadow-sm">
          <ClipboardCheck className="text-muted-foreground size-8" />
          <p className="text-muted-foreground text-sm">Nothing is waiting on review.</p>
        </div>
      ) : (
        <div className="bg-card overflow-hidden rounded-xl border shadow-sm">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Order</TableHead>
                <TableHead>Amount</TableHead>
                <TableHead>Deadline</TableHead>
                <TableHead className="w-8" />
              </TableRow>
            </TableHeader>
            <TableBody>
              {reviews.map((review) => (
                <TableRow key={review.run_id} className="group relative">
                  <TableCell>
                    <Link
                      href={`/review/${review.run_id}`}
                      className="before:absolute before:inset-0 font-medium"
                    >
                      {review.order_id}
                    </Link>
                  </TableCell>
                  <TableCell>
                    {(review.amount_minor / 100).toFixed(2)} {review.currency}
                  </TableCell>
                  <TableCell>
                    <span title={new Date(review.review_deadline).toLocaleString()}>
                      {relativeTime(review.review_deadline)}
                    </span>
                  </TableCell>
                  <TableCell>
                    <ChevronRight className="text-muted-foreground size-4 transition-transform group-hover:translate-x-0.5" />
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

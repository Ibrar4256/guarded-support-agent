import Link from "next/link";
import { auth } from "@clerk/nextjs/server";
import { apiFetch } from "@/lib/api";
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
    <main className="mx-auto flex max-w-3xl flex-1 flex-col gap-4 p-6">
      <h1 className="text-xl font-semibold">Pending reviews</h1>
      {reviews.length === 0 ? (
        <p className="text-muted-foreground text-sm">Nothing is waiting on review.</p>
      ) : (
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Run</TableHead>
              <TableHead>Order</TableHead>
              <TableHead>Amount</TableHead>
              <TableHead>Deadline</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {reviews.map((review) => (
              <TableRow key={review.run_id}>
                <TableCell>
                  <Link href={`/review/${review.run_id}`} className="underline">
                    {review.run_id}
                  </Link>
                </TableCell>
                <TableCell>{review.order_id}</TableCell>
                <TableCell>
                  {(review.amount_minor / 100).toFixed(2)} {review.currency}
                </TableCell>
                <TableCell>{new Date(review.review_deadline).toLocaleString()}</TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      )}
    </main>
  );
}

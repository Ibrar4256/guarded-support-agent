// A one-line chat-list snippet for a conversation's latest event (as `GET /conversations`'
// `preview` field returns it — the same customer_view allowlist both live streams use, so
// this is never more than what the customer may already see elsewhere).

type Preview = { kind: string } & Record<string, unknown>;

const TEMPLATE_PREVIEW: Record<string, (payload: Preview) => string> = {
  processing: () => "Your refund is being processed.",
  awaiting_review: () => "Awaiting reviewer approval.",
  needs_person: () => "Escalated to a person.",
  try_again: () => "That took too long — try again.",
  rephrase: () => "Asked to rephrase.",
  review_declined: () => "Refund declined after review.",
  not_confirmed: () => "Refund outcome needs follow-up.",
  refund_issued: (payload) => {
    const amount = formatAmount(payload.amount_minor, payload.currency);
    return amount ? `Refund of ${amount} issued.` : "Refund issued.";
  },
};

function formatAmount(amountMinor: unknown, currency: unknown): string | undefined {
  if (typeof amountMinor !== "number" || typeof currency !== "string") {
    return undefined;
  }
  try {
    return new Intl.NumberFormat(undefined, { style: "currency", currency }).format(
      amountMinor / 100,
    );
  } catch {
    return undefined;
  }
}

export function previewText(preview: Preview | null): string {
  if (preview === null) {
    return "No messages yet.";
  }
  if (typeof preview.text === "string") {
    return preview.text;
  }
  const template = typeof preview.template === "string" ? preview.template : null;
  if (template !== null && template in TEMPLATE_PREVIEW) {
    return TEMPLATE_PREVIEW[template](preview);
  }
  if (preview.kind === "pending_review") {
    return "Waiting for reviewer approval.";
  }
  return "…";
}

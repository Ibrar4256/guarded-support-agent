import Link from "next/link";
import { ArrowLeft, Bot, Gavel, MessageSquare, Wrench } from "lucide-react";
import { auth } from "@clerk/nextjs/server";
import { notFound } from "next/navigation";
import { apiFetch, ApiError } from "@/lib/api";
import { Badge } from "@/components/ui/badge";

// GET /runs/{run_id}/trace (ADR-036): reviewer-only, a span tree run → turn → model call →
// tool step, plus the run's events, lookups and decisions. Events and model calls carry no
// timestamps, so turns and events are shown in their own order, never interleaved by a guess.
type ToolStep = {
  call_index: number;
  tool: string;
  arguments: Record<string, unknown> | null;
  result_kind: string;
  result_bytes: number | null;
};

type ModelCall = {
  step: number;
  purpose: string;
  recorded?: false;
  provider?: string;
  model?: string;
  outcome?: string;
  attempts?: number;
  input_tokens?: number | null;
  output_tokens?: number | null;
  cost_usd?: string | null;
  first_token_ms?: number | null;
  latency_ms?: number;
  tools: ToolStep[];
};

type Trace = {
  run: {
    run_id: string;
    customer: string;
    status: string;
    order_id: string | null;
    amount_minor: number | null;
    currency: string | null;
    escalation_reason: string | null;
    escalation_resolved_at: string | null;
  };
  events: { id: number; kind: string; payload: Record<string, unknown> }[];
  turns: { turn_id: string | null; calls: ModelCall[] }[];
  lookups: { order_id: string; looked_up_at: string | null }[];
  decisions: {
    stage: string;
    outcome: string;
    rule_ids: string[];
    decided_by: string;
    decided_at: string | null;
  }[];
  totals: {
    calls: number;
    input_tokens: number;
    output_tokens: number;
    cost_usd: string | null;
    latency_ms: number;
  };
};

const RESULT_STYLE: Record<string, string> = {
  ok: "bg-green-100 text-green-800 dark:bg-green-900 dark:text-green-100",
  proposal: "bg-blue-100 text-blue-800 dark:bg-blue-900 dark:text-blue-100",
  escalation: "bg-purple-100 text-purple-800 dark:bg-purple-900 dark:text-purple-100",
  malformed: "bg-red-100 text-red-800 dark:bg-red-900 dark:text-red-100",
};

function eventText(event: Trace["events"][number]): string {
  const { payload } = event;
  if (typeof payload.text === "string") {
    return payload.text;
  }
  if (typeof payload.template === "string") {
    return `template: ${payload.template}`;
  }
  return JSON.stringify(payload);
}

function CallRow({ call }: { call: ModelCall }) {
  return (
    <li className="flex flex-col gap-2 rounded-lg border p-3">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-sm">
        <Bot className="text-muted-foreground size-4" />
        <span className="font-medium">
          Step {call.step} · {call.purpose}
        </span>
        {call.recorded === false ? (
          <span className="text-muted-foreground text-xs">call not recorded</span>
        ) : (
          <span className="text-muted-foreground font-mono text-xs">
            {call.model} · {call.outcome} · {call.input_tokens ?? "?"}→{call.output_tokens ?? "?"}{" "}
            tok · {call.latency_ms} ms
            {call.cost_usd != null && ` · $${call.cost_usd}`}
          </span>
        )}
      </div>
      {call.tools.map((tool) => (
        <div key={tool.call_index} className="bg-muted/40 ml-6 flex flex-col gap-1 rounded-md p-2">
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <Wrench className="text-muted-foreground size-3.5" />
            <code className="font-medium">{tool.tool}</code>
            <span
              className={`rounded px-1.5 py-0.5 text-xs ${RESULT_STYLE[tool.result_kind] ?? "bg-amber-100 text-amber-800 dark:bg-amber-900 dark:text-amber-100"}`}
            >
              {tool.result_kind}
            </span>
            {tool.result_bytes != null && (
              <span className="text-muted-foreground text-xs">{tool.result_bytes} bytes</span>
            )}
          </div>
          {tool.arguments && (
            <pre className="text-muted-foreground overflow-x-auto text-xs">
              {JSON.stringify(tool.arguments)}
            </pre>
          )}
        </div>
      ))}
    </li>
  );
}

export default async function RunTracePage({
  params,
}: {
  params: Promise<{ runId: string }>;
}) {
  const { runId } = await params;
  const { getToken } = await auth();
  const token = await getToken();

  let trace: Trace;
  try {
    trace = await apiFetch<Trace>(`/runs/${runId}/trace`, token);
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) {
      notFound();
    }
    throw error;
  }
  const { run, totals } = trace;

  return (
    <main className="mx-auto flex w-full max-w-3xl flex-1 flex-col gap-3 p-4 sm:p-6">
      <Link
        href="/review"
        className="text-muted-foreground hover:text-foreground flex w-fit items-center gap-1.5 text-sm"
      >
        <ArrowLeft className="size-4" />
        Reviewer console
      </Link>

      <div className="bg-card flex flex-col gap-6 rounded-xl border p-4 shadow-sm sm:p-6">
        <div>
          <h1 className="text-xl font-semibold">Run trace</h1>
          <p className="text-muted-foreground font-mono text-xs">{run.run_id}</p>
          <div className="mt-2 flex flex-wrap gap-2 text-sm">
            <Badge variant="outline">{run.status}</Badge>
            {run.order_id && (
              <Badge variant="outline">
                {run.order_id}
                {run.amount_minor != null && ` · ${(run.amount_minor / 100).toFixed(2)} ${run.currency}`}
              </Badge>
            )}
            {run.escalation_reason && (
              <Badge variant="outline" className="font-mono">
                {run.escalation_reason}
                {run.escalation_resolved_at && " · resolved"}
              </Badge>
            )}
          </div>
        </div>

        <section className="bg-muted/40 grid grid-cols-2 gap-3 rounded-lg border p-4 text-sm sm:grid-cols-4">
          <div>
            <div className="text-muted-foreground text-xs">Model calls</div>
            <div className="font-medium">{totals.calls}</div>
          </div>
          <div>
            <div className="text-muted-foreground text-xs">Tokens in → out</div>
            <div className="font-medium">
              {totals.input_tokens} → {totals.output_tokens}
            </div>
          </div>
          <div>
            <div className="text-muted-foreground text-xs">Model time</div>
            <div className="font-medium">{totals.latency_ms} ms</div>
          </div>
          <div>
            <div className="text-muted-foreground text-xs">Cost (list price)</div>
            <div className="font-medium">
              {totals.cost_usd != null ? `$${totals.cost_usd}` : "unpriced"}
            </div>
          </div>
        </section>

        <section>
          <h2 className="mb-2 flex items-center gap-2 text-sm font-medium">
            <MessageSquare className="size-4" /> What the customer saw
          </h2>
          <ol className="flex flex-col gap-1.5">
            {trace.events.map((event) => (
              <li key={event.id} className="flex gap-3 text-sm">
                <code className="text-muted-foreground w-36 shrink-0 text-xs">{event.kind}</code>
                <span className="min-w-0 break-words">{eventText(event)}</span>
              </li>
            ))}
          </ol>
        </section>

        <section>
          <h2 className="mb-2 flex items-center gap-2 text-sm font-medium">
            <Bot className="size-4" /> Turns, model calls and tool steps
          </h2>
          {trace.turns.length === 0 ? (
            <p className="text-muted-foreground text-sm">No model calls recorded for this run.</p>
          ) : (
            <ol className="flex flex-col gap-4">
              {trace.turns.map((turn, index) => (
                <li key={turn.turn_id ?? index}>
                  <div className="text-muted-foreground mb-1.5 font-mono text-xs">
                    Turn {index + 1} {turn.turn_id && `· ${turn.turn_id}`}
                  </div>
                  <ol className="flex flex-col gap-2">
                    {turn.calls.map((call) => (
                      <CallRow key={`${call.purpose}-${call.step}`} call={call} />
                    ))}
                  </ol>
                </li>
              ))}
            </ol>
          )}
        </section>

        <section>
          <h2 className="mb-2 flex items-center gap-2 text-sm font-medium">
            <Gavel className="size-4" /> Decisions
          </h2>
          {trace.decisions.length === 0 ? (
            <p className="text-muted-foreground text-sm">No policy decisions on this run.</p>
          ) : (
            <ol className="flex flex-col gap-2">
              {trace.decisions.map((decision, index) => (
                <li key={index} className="flex flex-col gap-1 rounded-lg border p-3 text-sm">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-medium">{decision.stage}</span>
                    <Badge variant="outline">{decision.outcome}</Badge>
                    <span className="text-muted-foreground text-xs">by {decision.decided_by}</span>
                  </div>
                  {decision.rule_ids.length > 0 && (
                    <div className="flex flex-wrap gap-1.5">
                      {decision.rule_ids.map((rule) => (
                        <Badge key={rule} variant="outline" className="font-mono text-[0.65rem]">
                          {rule}
                        </Badge>
                      ))}
                    </div>
                  )}
                </li>
              ))}
            </ol>
          )}
        </section>
      </div>
    </main>
  );
}

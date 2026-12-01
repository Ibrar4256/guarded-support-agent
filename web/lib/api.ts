// A typed client for the chat API (ADR-031). Error responses are always
// `{"error": "<code>"}`, the status carries the kind of error, and a 429/503
// may carry Retry-After — see ADR-032's error-state mapping.

// Exported for lib/use-turn-stream.ts and lib/use-event-stream.ts: an SSE response
// can't go through apiFetch below (it always parses the body as JSON), so the
// stream hooks build their own fetch() calls against the same base URL and reuse
// this error-body parsing for the plain JSON error a stream request can still get
// before any bytes of the stream are sent.
export const API_BASE_URL =
  process.env.NEXT_PUBLIC_AGENT_API_URL ?? "http://127.0.0.1:8100";

export class ApiError extends Error {
  constructor(
    public readonly status: number,
    public readonly code: string,
    public readonly retryAfterSeconds?: number,
  ) {
    super(code);
    this.name = "ApiError";
  }
}

export async function parseErrorBody(response: Response): Promise<string> {
  try {
    const body = (await response.json()) as { error?: string };
    return body.error ?? "unknown_error";
  } catch {
    return "unknown_error";
  }
}

export async function apiFetch<T>(
  path: string,
  token: string | null,
  init?: RequestInit,
): Promise<T> {
  const response = await fetch(`${API_BASE_URL}${path}`, {
    ...init,
    headers: {
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...(init?.body ? { "Content-Type": "application/json" } : {}),
      ...init?.headers,
    },
  });

  if (!response.ok) {
    const code = await parseErrorBody(response);
    const retryAfter = response.headers.get("Retry-After");
    throw new ApiError(
      response.status,
      code,
      retryAfter ? Number(retryAfter) : undefined,
    );
  }

  if (response.status === 204) {
    return undefined as T;
  }
  return (await response.json()) as T;
}

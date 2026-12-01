// Hand-rolled SSE framing (ADR-032 Part 2 addendum): neither chat-stream endpoint can use
// the browser's native EventSource, which can't send an Authorization header or set
// Last-Event-ID on a first connection — both are required here (ADR-031). Frames match the
// server's own `sse()` encoding (services/agent/src/agent/api/turn_stream.py): optional
// `id:` line, `event:` line, one `data:` line, blank-line terminated; `: keepalive` is a
// bare comment with no data.

export interface SseFrame {
  event: string;
  id?: number;
  data: string;
}

export async function* readSSE(response: Response): AsyncGenerator<SseFrame> {
  const body = response.body;
  if (!body) {
    return;
  }
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) {
        return;
      }
      buffer += decoder.decode(value, { stream: true });
      let separatorIndex: number;
      while ((separatorIndex = buffer.indexOf("\n\n")) !== -1) {
        const frame = parseFrame(buffer.slice(0, separatorIndex));
        buffer = buffer.slice(separatorIndex + 2);
        if (frame) {
          yield frame;
        }
      }
    }
  } finally {
    reader.releaseLock();
  }
}

function parseFrame(raw: string): SseFrame | null {
  let event = "message";
  let id: number | undefined;
  const dataLines: string[] = [];
  for (const line of raw.split("\n")) {
    if (line.startsWith(":")) {
      continue;
    }
    if (line.startsWith("event:")) {
      event = line.slice("event:".length).trim();
    } else if (line.startsWith("id:")) {
      id = Number(line.slice("id:".length).trim());
    } else if (line.startsWith("data:")) {
      dataLines.push(line.slice("data:".length).trim());
    }
  }
  if (dataLines.length === 0) {
    return null; // a bare keepalive comment
  }
  return { event, id, data: dataLines.join("\n") };
}

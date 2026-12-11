import { setImmediate } from 'node:timers';

import { vi } from 'vitest';

/** One request the code under test has sent and the test has not answered. */
export interface Call {
  readonly method: string;
  readonly url: URL;
  readonly headers: Headers;
  readonly body: unknown;
  readonly signal: AbortSignal | undefined;
  /** Answers the request. */
  respond(response: Response): void;
  /** Fails the request as a dropped connection does. */
  fail(): void;
  /** Answers with an open SSE response the test then writes to. */
  stream(): StreamHandle;
}

/** The server end of an open SSE response. */
export interface StreamHandle {
  /** Writes raw text. */
  write(text: string): void;
  /** Writes raw bytes. */
  bytes(bytes: Uint8Array): void;
  /** Writes one record frame as a server does (CONTRACT.md §8.3). */
  record(seq: number, event: unknown): void;
  /** Closes the response, as a server may at any frame boundary. */
  close(): void;
  /** Breaks the connection. */
  drop(): void;
}

const BASE = 'https://chat.test/api';
const VERSION = '0.1.0';

/**
 * Builds a JSON response that carries the contract version header.
 *
 * @param status - The HTTP status.
 * @param body - The JSON body.
 * @param headers - Headers to add or replace.
 * @returns The response.
 */
export function json(
  status: number,
  body: unknown,
  headers: Record<string, string> = {},
): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      'Content-Type': 'application/json',
      'Tack-Kit-Contract': VERSION,
      ...headers,
    },
  });
}

/**
 * Builds an error response (CONTRACT.md §9.1).
 *
 * @param status - The HTTP status.
 * @param code - The error code.
 * @param headers - Headers to add or replace.
 * @returns The response.
 */
export function failure(
  status: number,
  code: string,
  headers: Record<string, string> = {},
): Response {
  return json(status, { code, message: `Refused: ${code}.` }, headers);
}

/**
 * Lets every promise and stream callback that is ready run. Timers are
 * faked in these tests, so this never moves time.
 */
export async function settle(): Promise<void> {
  for (let round = 0; round < 6; round += 1) {
    await new Promise((resolve) => setImmediate(resolve));
  }
}

/**
 * Moves the faked clock and lets the code that woke up run.
 *
 * @param ms - The time to pass.
 */
export async function advance(ms: number): Promise<void> {
  await vi.advanceTimersByTimeAsync(ms);
  await settle();
}

/** A `fetch` that hands every request to the test. */
export class FakeServer {
  readonly baseUrl = BASE;
  /** The paths of every request sent so far, with their query. */
  readonly sent: string[] = [];
  /** When false, `/health` requests wait for the test like any other. */
  answerHealth = true;
  private readonly waiting: Call[] = [];

  readonly fetch: typeof fetch = (input, init) => {
    const url = new URL(input as string);
    const path = url.pathname.slice(new URL(BASE).pathname.length) + url.search;
    return new Promise<Response>((resolve, reject) => {
      const signal = init?.signal ?? undefined;
      const abort = (): void => {
        reject(signal?.reason as Error);
      };
      if (signal?.aborted === true) {
        abort();
        return;
      }
      signal?.addEventListener('abort', abort);
      if (this.answerHealth && path === '/health') {
        resolve(json(200, { status: 'ok', contract: VERSION, limits: {} }));
        return;
      }
      this.sent.push(path);
      this.waiting.push({
        method: init?.method ?? 'GET',
        url,
        headers: new Headers(init?.headers),
        body:
          typeof init?.body === 'string'
            ? (JSON.parse(init.body) as unknown)
            : undefined,
        signal,
        respond: resolve,
        fail: () => {
          reject(new TypeError('fetch failed'));
        },
        stream: () => openStream(resolve, signal),
      });
    });
  };

  /** The paths of the requests that wait for an answer. */
  get pending(): string[] {
    return this.waiting.map(
      (call) =>
        call.url.pathname.slice(new URL(BASE).pathname.length) +
        call.url.search,
    );
  }

  /**
   * Takes the oldest waiting request, which must be for `path`.
   *
   * @param method - The expected method.
   * @param path - The expected path with its query, relative to the base URL.
   * @returns The request.
   */
  take(method: 'GET' | 'POST', path: string): Call {
    const call = this.waiting.shift();
    const actual =
      call === undefined
        ? 'nothing'
        : `${call.method} ${call.url.pathname.slice(new URL(BASE).pathname.length)}${call.url.search}`;
    if (call === undefined || actual !== `${method} ${path}`) {
      throw new Error(`Expected ${method} ${path}, the client sent ${actual}.`);
    }
    return call;
  }
}

function openStream(
  resolve: (response: Response) => void,
  signal: AbortSignal | undefined,
): StreamHandle {
  const encoder = new TextEncoder();
  let controller: ReadableStreamDefaultController<Uint8Array> | undefined;
  let ended = false;
  const body = new ReadableStream<Uint8Array>({
    start(started) {
      controller = started;
    },
    // The client cancelled the body: later writes go nowhere.
    cancel() {
      ended = true;
    },
  });
  const end = (action: () => void): void => {
    if (ended) return;
    ended = true;
    action();
  };
  // A real fetch errors the body when its request is aborted.
  signal?.addEventListener('abort', () => {
    end(() => controller?.error(signal.reason));
  });
  resolve(
    new Response(body, {
      status: 200,
      headers: {
        'Content-Type': 'text/event-stream; charset=utf-8',
        'Tack-Kit-Contract': VERSION,
      },
    }),
  );
  const handle: StreamHandle = {
    write: (text) => {
      handle.bytes(encoder.encode(text));
    },
    bytes: (bytes) => {
      if (!ended) controller?.enqueue(bytes);
    },
    record: (seq, event) => {
      handle.write(`id: ${String(seq)}\ndata: ${JSON.stringify(event)}\n\n`);
    },
    close: () => {
      end(() => controller?.close());
    },
    drop: () => {
      end(() => controller?.error(new TypeError('terminated')));
    },
  };
  return handle;
}

import { type ClientErrorCode } from '@chat-kit/core';

/** The fields of a {@link ChatKitError}. */
export interface ChatKitErrorInit {
  /** A wire error code (CONTRACT.md §9.2) or a client-only code (§9.4). */
  readonly code: string;
  /** Text that is safe to show to the user. */
  readonly message: string;
  /**
   * The HTTP status of the response, or 0 when no response arrived or its
   * body could not be read. A `network` error for an error response without
   * an error body keeps that response's status (CONTRACT.md §9.4). A failing
   * token provider reports `unauthorized` with 401.
   */
  readonly status: number;
  /** Whether doing the same thing again can succeed. */
  readonly retryable: boolean;
  /** How long the server asked the client to wait, from `Retry-After`. */
  readonly retryAfterMs?: number;
  /** The error that caused this one. */
  readonly cause?: unknown;
}

/**
 * A failure of a request or of the connection: an error body from the
 * server, or one of the client-only codes `network`, `contract_mismatch` and
 * `invalid_event`.
 */
export class ChatKitError extends Error {
  /** A wire error code (CONTRACT.md §9.2) or a client-only code (§9.4). */
  readonly code: string;
  /**
   * The HTTP status of the response, or 0 when no response arrived or its
   * body could not be read. A `network` error for an error response without
   * an error body keeps that response's status (CONTRACT.md §9.4). A failing
   * token provider reports `unauthorized` with 401.
   */
  readonly status: number;
  /** Whether doing the same thing again can succeed. */
  readonly retryable: boolean;
  /** How long the server asked the client to wait, from `Retry-After`. */
  readonly retryAfterMs?: number;

  /**
   * Creates an error.
   *
   * @param init - The error's fields.
   */
  constructor(init: ChatKitErrorInit) {
    super(
      init.message,
      init.cause === undefined ? undefined : { cause: init.cause },
    );
    this.name = 'ChatKitError';
    this.code = init.code;
    this.status = init.status;
    this.retryable = init.retryable;
    if (init.retryAfterMs !== undefined) this.retryAfterMs = init.retryAfterMs;
  }
}

/**
 * Builds an error with a client-only code and no HTTP status.
 *
 * @param code - The client-only code.
 * @param message - Text for logs and for the user.
 * @param cause - The error that caused this one.
 * @returns The error; only `network` is retryable.
 */
export function clientError(
  code: ClientErrorCode,
  message: string,
  cause?: unknown,
): ChatKitError {
  return new ChatKitError({
    code,
    message,
    status: 0,
    retryable: code === 'network',
    cause,
  });
}

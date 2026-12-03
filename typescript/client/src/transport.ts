import {
  CONTRACT_VERSION,
  defaultHttpErrorRetryable,
  isCompatibleContract,
  parseContractVersion,
} from '@chat-kit/core';

import { ChatKitError, clientError } from './errors.js';

/** Why the client asks for a token. */
export interface TokenRequest {
  /**
   * True when the server refused the last token with `401`. The provider
   * must then return a new token, not a cached one.
   */
  readonly refresh: boolean;
}

/** The connection settings shared by every request. */
export interface TransportOptions {
  /**
   * The URL the route paths are appended to, absolute or relative to the
   * page. Any account or version segment belongs here (CONTRACT.md §7.0).
   */
  readonly baseUrl: string;
  /**
   * Returns the Bearer token for a request, or undefined to send none, as
   * with cookie authentication.
   */
  readonly getToken?: (
    request: TokenRequest,
  ) => string | undefined | Promise<string | undefined>;
  /** The `fetch` to use. Defaults to the global one. */
  readonly fetch?: typeof fetch;
  /** The `credentials` mode of every request, for cookie authentication. */
  readonly credentials?: RequestCredentials;
  /** Receives a warning that does not stop the client. */
  readonly onWarning?: (message: string) => void;
}

/** A query value; undefined leaves the parameter out. */
export type QueryValue = string | number | boolean | undefined;

/** Where a request goes: a route path or a URL used as given. */
export type TransportTarget =
  | {
      /** The route path, starting with `/`. It is appended to the base URL. */
      readonly path: string;
      readonly url?: never;
    }
  | {
      /**
       * A URL used as given, never joined to the base URL. A relative URL is
       * resolved as `fetch` resolves it, against the page.
       */
      readonly url: string;
      readonly path?: never;
    };

/** One request. */
export type TransportRequest = TransportTarget & {
  /** The HTTP method. */
  readonly method: 'GET' | 'POST';
  /** The query parameters. */
  readonly query?: Readonly<Record<string, QueryValue>>;
  /** The JSON body of a `POST`. */
  readonly body?: unknown;
  /** The `Accept` header. Defaults to `application/json`. */
  readonly accept?: string;
  /** Aborts the request. */
  readonly signal?: AbortSignal;
  /** False for `/health`, which takes no credentials (CONTRACT.md §7.8). */
  readonly authenticated?: boolean;
  /**
   * False for `/health`: its header names the server's default version,
   * which need not be the one the client is served (CONTRACT.md §1.5).
   */
  readonly checkVersion?: boolean;
};

const VERSION_HEADER = 'Chat-Kit-Contract';
const DELTA_SECONDS = /^[0-9]+$/;
const MONTHS = [
  'Jan',
  'Feb',
  'Mar',
  'Apr',
  'May',
  'Jun',
  'Jul',
  'Aug',
  'Sep',
  'Oct',
  'Nov',
  'Dec',
] as const;
const MONTH = `(${MONTHS.join('|')})`;
// RFC 9110 §5.6.7 allows the second 60, a leap second.
const TIME = '([01][0-9]|2[0-3]):([0-5][0-9]):([0-5][0-9]|60)';
// The three HTTP-date forms of RFC 9110 §5.6.7: IMF-fixdate, then the
// obsolete RFC 850 and asctime forms, which recipients must also accept.
const IMF_FIXDATE = new RegExp(
  `^(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun), ([0-9]{2}) ${MONTH} ([0-9]{4}) ${TIME} GMT$`,
);
const RFC850_DATE = new RegExp(
  `^(?:Mon|Tues|Wednes|Thurs|Fri|Satur|Sun)day, ([0-9]{2})-${MONTH}-([0-9]{2}) ${TIME} GMT$`,
);
const ASCTIME_DATE = new RegExp(
  `^(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun) ${MONTH} ([0-9 ][0-9]) ${TIME} ([0-9]{4})$`,
);

// CONTRACT.md §8.7 and §9.1: the statuses worth trying again.
function isRetryableStatus(status: number): boolean {
  return status >= 500 || status === 408 || status === 429;
}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/**
 * Reads an HTTP-date, which is always GMT. `Date.parse` alone is no check:
 * it takes many other strings for a date, and reads asctime as local time.
 */
function httpDate(text: string, now: number): number | undefined {
  let fields: string[];
  let match = IMF_FIXDATE.exec(text);
  if (match !== null) {
    const [, day = '', month = '', year = '', ...time] = match;
    fields = [year, month, day, ...time];
  } else if ((match = RFC850_DATE.exec(text)) !== null) {
    const [, day = '', month = '', year = '', ...time] = match;
    // RFC 9110 §5.6.7: a two-digit year that would lie more than 50 years
    // ahead is in the century before.
    const thisYear = new Date(now).getUTCFullYear();
    let full = thisYear - (thisYear % 100) + Number(year);
    if (full > thisYear + 50) full -= 100;
    fields = [String(full), month, day, ...time];
  } else if ((match = ASCTIME_DATE.exec(text)) !== null) {
    const [
      ,
      month = '',
      day = '',
      hours = '',
      minutes = '',
      seconds = '',
      year = '',
    ] = match;
    fields = [year, month, day, hours, minutes, seconds];
  } else {
    return undefined;
  }
  const [year, monthName, day, hours, minutes, seconds] = fields;
  const month = MONTHS.indexOf(monthName as (typeof MONTHS)[number]);
  const [y = 0, d = 0, h = 0, m = 0, sec = 0] = [
    year,
    day,
    hours,
    minutes,
    seconds,
  ].map(Number);
  const date = new Date(Date.UTC(y, month, d, h, m, sec));
  // The patterns hold the time in range; `Date.UTC` would roll a day such as
  // 31 Feb over into the next month.
  return date.getUTCMonth() === month ? date.getTime() : undefined;
}

/**
 * Reads a `Retry-After` value in either form the contract allows
 * (CONTRACT.md §7.9): delta-seconds, or an HTTP-date in any of the three
 * forms of RFC 9110 §5.6.7.
 *
 * @param value - The header value, or null when the header is absent.
 * @param now - The current time in milliseconds.
 * @returns The wait in milliseconds, or undefined when there is no usable value.
 */
export function parseRetryAfter(
  value: string | null,
  now: number,
): number | undefined {
  if (value === null) return undefined;
  const text = value.trim();
  if (DELTA_SECONDS.test(text)) return Number(text) * 1000;
  const date = httpDate(text, now);
  return date === undefined ? undefined : Math.max(0, date - now);
}

/**
 * Sends requests with the contract's headers, turns failures into
 * {@link ChatKitError} and watches the contract version of every response.
 */
export class Transport {
  private readonly options: TransportOptions;
  private readonly fatalListeners = new Set<(error: ChatKitError) => void>();
  private fatalError: ChatKitError | undefined;
  private negotiatedVersion: string | undefined;
  private warned = false;

  /**
   * Creates a transport.
   *
   * @param options - The connection settings.
   */
  constructor(options: TransportOptions) {
    this.options = options;
  }

  /** The contract version the server answered with, once known. */
  get contractVersion(): string | undefined {
    return this.negotiatedVersion;
  }

  /** The error that stopped this transport for good, if any. */
  get fatal(): ChatKitError | undefined {
    return this.fatalError;
  }

  /**
   * Calls `listener` when the transport stops for good.
   *
   * @param listener - Receives the error that stopped the transport.
   * @returns The function that removes the listener.
   */
  onFatal(listener: (error: ChatKitError) => void): () => void {
    this.fatalListeners.add(listener);
    return () => {
      this.fatalListeners.delete(listener);
    };
  }

  /**
   * Records the version a response names and stops the transport when it is
   * incompatible (CONTRACT.md §1.5).
   *
   * @param version - The server's version, or null when the response has none.
   * @throws ChatKitError `contract_mismatch` when the version is incompatible.
   */
  acceptVersion(version: string | null): void {
    if (version === null || parseContractVersion(version) === undefined) {
      if (!this.warned) {
        this.warned = true;
        this.options.onWarning?.(
          `The server sent no usable ${VERSION_HEADER} header; its contract version is unknown.`,
        );
      }
      return;
    }
    if (isCompatibleContract(version, CONTRACT_VERSION)) {
      this.negotiatedVersion ??= version;
      return;
    }
    this.stopForVersion(version);
  }

  /**
   * Makes the version `/health` chose the negotiated one. It replaces a
   * version an earlier response header reported, because `/health` lists
   * every version the server serves (CONTRACT.md §1.5).
   *
   * @param version - The version `/health` lists that the server answers
   *   this client in.
   * @throws ChatKitError `contract_mismatch` when the version is incompatible.
   */
  negotiate(version: string): void {
    if (!isCompatibleContract(version, CONTRACT_VERSION)) {
      this.stopForVersion(version);
    }
    this.negotiatedVersion = version;
  }

  private stopForVersion(version: string): never {
    return this.stop(
      clientError(
        'contract_mismatch',
        `The server speaks contract ${version}; this client speaks ${CONTRACT_VERSION}.`,
      ),
    );
  }

  /**
   * Stops the transport for good: every later request fails with `error`
   * without being sent.
   *
   * @param error - The reason.
   * @throws The same error, so a caller can stop in one statement.
   */
  stop(error: ChatKitError): never {
    if (this.fatalError === undefined) {
      this.fatalError = error;
      for (const listener of [...this.fatalListeners]) listener(error);
    }
    throw this.fatalError;
  }

  /**
   * Sends a request and returns its successful response.
   *
   * @param request - The request.
   * @returns A response with a 2xx status.
   * @throws ChatKitError for an error response, a network failure or a
   *   contract mismatch. An aborted request rejects with the abort reason,
   *   and a body that `JSON.stringify` cannot encode with its `TypeError`,
   *   before anything is sent.
   */
  async send(request: TransportRequest): Promise<Response> {
    let response = await this.attempt(request, false);
    if (
      response.status === 401 &&
      request.authenticated !== false &&
      this.options.getToken !== undefined
    ) {
      // CONTRACT.md §8.7: refresh the token and retry once.
      await response.body?.cancel();
      response = await this.attempt(request, true);
    }
    if (response.ok) return response;
    throw await this.errorOf(response);
  }

  /**
   * Sends a request and returns the JSON object of its response.
   *
   * @param request - The request.
   * @returns The parsed body.
   * @throws ChatKitError as {@link Transport.send}, and `network` when the
   *   body is not a JSON object.
   */
  async json(request: TransportRequest): Promise<Record<string, unknown>> {
    const response = await this.send(request);
    let body: unknown;
    try {
      body = await response.json();
    } catch (error) {
      if (request.signal?.aborted === true) throw error;
      throw clientError('network', 'The response is not JSON.', error);
    }
    if (!isObject(body)) {
      throw clientError('network', 'The response is not a JSON object.');
    }
    return body;
  }

  private url(request: TransportRequest): string {
    const path =
      request.url ?? this.options.baseUrl.replace(/\/+$/, '') + request.path;
    const query = new URLSearchParams();
    for (const [name, value] of Object.entries(request.query ?? {})) {
      if (value !== undefined) query.set(name, String(value));
    }
    const search = query.toString();
    return search === '' ? path : `${path}?${search}`;
  }

  private async token(refresh: boolean): Promise<string | undefined> {
    try {
      return await this.options.getToken?.({ refresh });
    } catch (error) {
      throw new ChatKitError({
        code: 'unauthorized',
        message: 'The token provider failed.',
        status: 401,
        retryable: false,
        cause: error,
      });
    }
  }

  private async attempt(
    request: TransportRequest,
    refresh: boolean,
  ): Promise<Response> {
    // CONTRACT.md §1.5: once stopped, nothing more is sent, not even the
    // retry of a request that was already on its way.
    this.throwIfStopped();
    // A body or a query that cannot be encoded is the caller's error, thrown
    // as it is: nothing was sent, so it must not look like an outage.
    const url = this.url(request);
    const body =
      request.body === undefined ? undefined : JSON.stringify(request.body);
    const headers: Record<string, string> = {
      Accept: request.accept ?? 'application/json',
      [VERSION_HEADER]: CONTRACT_VERSION,
    };
    if (body !== undefined) headers['Content-Type'] = 'application/json';
    if (request.authenticated !== false) {
      const token = await this.token(refresh);
      if (token !== undefined) headers.Authorization = `Bearer ${token}`;
      // The transport may have stopped while the token provider ran.
      this.throwIfStopped();
    }
    const send = this.options.fetch ?? fetch;
    let response: Response;
    try {
      response = await send(url, {
        method: request.method,
        headers,
        ...(body === undefined ? {} : { body }),
        ...(request.signal === undefined ? {} : { signal: request.signal }),
        ...(this.options.credentials === undefined
          ? {}
          : { credentials: this.options.credentials }),
      });
    } catch (error) {
      if (request.signal?.aborted === true) throw error;
      throw clientError('network', 'The server could not be reached.', error);
    }
    if (request.checkVersion !== false) {
      try {
        this.acceptVersion(response.headers.get(VERSION_HEADER));
      } catch (error) {
        await response.body?.cancel();
        throw error;
      }
    }
    return response;
  }

  private throwIfStopped(): void {
    if (this.fatalError !== undefined) throw this.fatalError;
  }

  private async errorOf(response: Response): Promise<ChatKitError> {
    const retryAfterMs = parseRetryAfter(
      response.headers.get('Retry-After'),
      Date.now(),
    );
    let body: unknown;
    try {
      body = await response.json();
    } catch {
      body = undefined;
    }
    if (
      !isObject(body) ||
      typeof body.code !== 'string' ||
      typeof body.message !== 'string'
    ) {
      // CONTRACT.md §9.4: an error without an error body is `network`, and
      // keeps its status so that a refusal is still told from an outage.
      const { status } = response;
      return new ChatKitError({
        code: 'network',
        message: `The server answered ${String(status)} without an error body.`,
        status,
        retryable: isRetryableStatus(status),
        ...(retryAfterMs === undefined ? {} : { retryAfterMs }),
      });
    }
    return new ChatKitError({
      code: body.code,
      message: body.message,
      status: response.status,
      // CONTRACT.md §9.1: without `retryable`, a code §9.2 does not list
      // follows its status, so an app's own 503 is still retried.
      retryable:
        typeof body.retryable === 'boolean'
          ? body.retryable
          : defaultHttpErrorRetryable(body.code) ||
            isRetryableStatus(response.status),
      ...(retryAfterMs === undefined ? {} : { retryAfterMs }),
    });
  }
}

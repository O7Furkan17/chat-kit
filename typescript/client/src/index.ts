/**
 * HTTP and streaming client for tack-kit servers.
 *
 * @packageDocumentation
 */

export {
  type ChatClient,
  type ChatClientOptions,
  type EventsQuery,
  type ListConversationsQuery,
  createChatClient,
} from './client.js';
export { TackKitError, type TackKitErrorInit } from './errors.js';
export {
  type AnswerCardOptions,
  type AppEvent,
  type ConnectionStatus,
  type ConversationSession,
  type SendIntentOptions,
  type SendOptions,
  type SentTurn,
  type SessionOptions,
  type SessionState,
} from './session.js';
export { type SseFrame, type SseParser, createSseParser } from './sse.js';
export { type TokenRequest } from './transport.js';

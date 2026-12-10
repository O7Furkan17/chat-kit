import type { MessageRole, TurnStatus } from './contract.gen.js';
import { type CardView, cardView, isFinalCard } from './cards.js';
import {
  type DecodedActivitySnapshot,
  type DecodedCardContent,
  type DecodedEvent,
  type DecodedRecord,
  type DecodedRunError,
  type DecodedRunInfo,
  type DecodedRunStarted,
  type LibraryNotice,
  decodeRecord,
} from './decode.js';
import { defaultRunErrorRetryable } from './errors.js';

/** A text message, streamed or complete. */
export interface MessageItem {
  readonly kind: 'message';
  readonly id: string;
  readonly role: MessageRole;
  readonly text: string;
  readonly state: 'streaming' | 'done';
  readonly turnId?: string;
}

/** A tool status line. */
export interface ToolItem {
  readonly kind: 'tool';
  readonly id: string;
  readonly label: string;
  readonly state: 'running' | 'done';
  readonly turnId?: string;
}

/** A card, kept at the position of its first snapshot. */
export interface CardItem {
  readonly kind: 'card';
  readonly id: string;
  readonly activityType: string;
  readonly view: CardView;
  readonly content: DecodedCardContent;
  readonly turnId?: string;
}

/** The user-side chip of an intent turn. */
export interface IntentItem {
  readonly kind: 'intent';
  readonly turnId: string;
  readonly intent: string;
  readonly label?: string;
}

/** The error line a `RUN_ERROR` draws. */
export interface ErrorItem {
  readonly kind: 'error';
  readonly turnId?: string;
  readonly code: string;
  readonly message: string;
  readonly retryable: boolean;
}

/** A queued turn, drawn after the running turn until it starts. */
export interface PendingItem {
  readonly kind: 'pending';
  readonly turnId: string;
  readonly source: 'text' | 'intent';
  readonly text?: string;
  readonly intent?: string;
  readonly label?: string;
}

/** One row of the timeline (CONTRACT.md §5.9). */
export type TimelineItem =
  MessageItem | ToolItem | CardItem | IntentItem | ErrorItem | PendingItem;

/**
 * What a reader derives from a log, as an immutable snapshot: the model of
 * CONTRACT.md §5.9 plus `keys` and `clientTurns`, which are conveniences of
 * this package and not part of the contract. Unchanged items keep their object
 * identity from one snapshot to the next, and `keys` keeps its identity while
 * only item contents change. `turns` and `clientTurns` have no prototype, so
 * `turns[id]` is safe for any id.
 */
export interface Timeline {
  /** The rows, in order of their first record, pending turns last. */
  readonly items: readonly TimelineItem[];
  /** A stable key per item, parallel to `items`. */
  readonly keys: readonly string[];
  /** Every turn the log names, with its derived status. */
  readonly turns: Readonly<Record<string, TurnStatus>>;
  /** Maps each `clientTurnId` the log names to its turn. */
  readonly clientTurns: Readonly<Record<string, string>>;
  /** The open run, if any. */
  readonly openRunId?: string;
  /** Whether `chat-kit.conversation_archived` was applied. */
  readonly archived: boolean;
  /** The `seq` of the last record taken, 0 at the start. */
  readonly cursor: number;
}

/** What a reader did with one record. */
export type ApplyResult =
  'applied' | 'skipped' | 'duplicate' | 'gap' | 'invalid' | 'unknown';

/** The outcome of applying one record. */
export interface ApplyOutcome {
  /** How the record changed the timeline. */
  readonly result: ApplyResult;
  /** Whether the client should report `invalid_event` (§2.6, §5.7). */
  readonly reported: boolean;
  /** Whether the app's event callback should receive the event (§1.4). */
  readonly app: boolean;
  /** The decoded record. */
  readonly record: DecodedRecord;
  /** Why the record was skipped, invalid or reported, for logs. */
  readonly issue?: string;
}

/**
 * Returns a key that identifies an item across snapshots, for example as a
 * React key.
 *
 * @param item - A timeline item.
 * @returns A key unique within one timeline.
 */
export function itemKey(item: TimelineItem): string {
  switch (item.kind) {
    case 'message':
    case 'tool':
    case 'card':
      return `${item.kind}:${item.id}`;
    default:
      return `${item.kind}:${item.turnId ?? ''}`;
  }
}

type Effect = Pick<ApplyOutcome, 'result' | 'reported' | 'issue'>;

const APPLIED: Effect = { result: 'applied', reported: false };

function skipped(issue: string): Effect {
  return { result: 'skipped', reported: true, issue };
}

function reportedApply(issue: string): Effect {
  return { result: 'applied', reported: true, issue };
}

type ToolPhase = 'running' | 'ended' | 'resulted';

/**
 * Builds a timeline from a conversation log, one record at a time.
 *
 * State is mutable inside and published as immutable snapshots, so applying a
 * text delta costs one small object, and a burst of records costs one
 * snapshot when it is read.
 */
export class TimelineBuilder {
  private cursor = 0;
  private readonly items: TimelineItem[] = [];
  private readonly itemKeys: string[] = [];
  private readonly positions = new Map<string, number>();
  /** The item kind bound to each `messageId`. */
  private readonly messageIds = new Map<
    string,
    'message' | 'card' | 'result'
  >();
  private readonly tools = new Map<string, ToolPhase>();
  private readonly openItems = new Set<string>();
  private openMessages = 0;
  private readonly turns = new Map<string, TurnStatus>();
  private readonly started = new Set<string>();
  /** Turns `turn_dequeued` removed, steered ones included. */
  private readonly dequeued = new Set<string>();
  /** The turns steered into the open run (§5.2). */
  private readonly runSteered = new Set<string>();
  /**
   * The user message the last record announced for a steered turn. Only the
   * next record can start it (CONTRACT.md §5.7).
   */
  private announced:
    { readonly messageId: string; readonly turnId: string } | undefined;
  private readonly clientTurns = new Map<string, string>();
  private readonly queue = new Map<string, PendingItem | undefined>();
  private openRunId: string | undefined;
  private archived = false;
  private archiveRunId: string | undefined;

  private snapshotCache: Timeline | undefined;
  private itemsChanged = true;
  private keysChanged = true;
  private turnsChanged = true;
  private lastItems: readonly TimelineItem[] = [];
  private lastKeys: readonly string[] = [];
  private lastTurns: Readonly<Record<string, TurnStatus>> = bareRecord(
    new Map<string, TurnStatus>(),
  );
  private lastClientTurns: Readonly<Record<string, string>> = bareRecord(
    new Map<string, string>(),
  );

  /**
   * Decodes and applies one raw record.
   *
   * @param record - A parsed record, `{seq, event}`.
   * @returns What the reader did with it.
   */
  apply(record: unknown): ApplyOutcome {
    return this.applyDecoded(decodeRecord(record));
  }

  /**
   * Applies one decoded record, following the receive algorithm of
   * CONTRACT.md §8.6 and the reader rules of §5.7.
   *
   * @param record - A record from `decodeRecord` or `decodeEvent`.
   * @returns What the reader did with it.
   */
  applyDecoded(record: DecodedRecord): ApplyOutcome {
    const { seq } = record;
    if (seq === undefined) {
      return {
        record,
        app: false,
        result: 'invalid',
        reported: true,
        issue: record.kind === 'invalid' ? record.reason : '',
      };
    }
    if (seq <= this.cursor) {
      return { record, app: false, result: 'duplicate', reported: false };
    }
    if (seq > this.cursor + 1) {
      return { record, app: false, result: 'gap', reported: false };
    }
    this.cursor = seq;
    this.snapshotCache = undefined;
    const announced = this.announced;
    this.announced = undefined;
    switch (record.kind) {
      case 'invalid':
        return {
          record,
          app: false,
          result: 'invalid',
          reported: true,
          issue: record.reason,
        };
      case 'unknown':
        // An unknown type is never the archive run's terminal event, so after
        // the archive notice it always breaks the last-record rule (§5.7).
        return this.archived
          ? {
              record,
              app: true,
              result: 'unknown',
              reported: true,
              issue: 'event after the archive notice',
            }
          : { record, app: true, result: 'unknown', reported: false };
      case 'event': {
        const afterArchive =
          this.archived && !this.isArchiveRunEnd(record.event);
        const effect = this.applyEvent(record.event, record.notice, announced);
        const app =
          record.event.type === 'CUSTOM' && record.notice === undefined;
        if (afterArchive && !effect.reported) {
          return {
            record,
            app,
            ...effect,
            reported: true,
            issue: 'event after the archive notice',
          };
        }
        return { record, app, ...effect };
      }
    }
  }

  /**
   * Returns the current timeline. The same object is returned until a record
   * is applied. The first call after a change copies the item list once, so
   * its cost grows with the number of items; read it once per frame, not once
   * per record.
   *
   * @returns An immutable snapshot.
   */
  snapshot(): Timeline {
    if (this.snapshotCache !== undefined) return this.snapshotCache;
    if (this.itemsChanged) {
      const pending = [...this.queue.values()].filter(
        (item) => item !== undefined,
      );
      this.lastItems =
        pending.length === 0 ? this.items.slice() : [...this.items, ...pending];
      this.itemsChanged = false;
      if (this.keysChanged) {
        this.lastKeys = [...this.itemKeys, ...pending.map(itemKey)];
        this.keysChanged = false;
      }
    }
    if (this.turnsChanged) {
      this.lastTurns = bareRecord(this.turns);
      this.lastClientTurns = bareRecord(this.clientTurns);
      this.turnsChanged = false;
    }
    this.snapshotCache = {
      items: this.lastItems,
      keys: this.lastKeys,
      turns: this.lastTurns,
      clientTurns: this.lastClientTurns,
      ...(this.openRunId === undefined ? {} : { openRunId: this.openRunId }),
      archived: this.archived,
      cursor: this.cursor,
    };
    return this.snapshotCache;
  }

  private isArchiveRunEnd(event: DecodedEvent): boolean {
    return (
      (event.type === 'RUN_FINISHED' || event.type === 'RUN_ERROR') &&
      this.openRunId !== undefined &&
      this.openRunId === this.archiveRunId
    );
  }

  private applyEvent(
    event: DecodedEvent,
    notice: LibraryNotice | undefined,
    announced:
      { readonly messageId: string; readonly turnId: string } | undefined,
  ): Effect {
    switch (event.type) {
      case 'RUN_STARTED':
        return this.runStarted(event);
      case 'RUN_FINISHED': {
        if (this.openRunId === undefined) return skipped('no run is open');
        if (event.runId !== this.openRunId)
          return skipped('runId is not the open run');
        const leftOpen = this.closeRun(
          event.outcome.type === 'cancelled' ? 'cancelled' : 'succeeded',
        );
        return leftOpen ? reportedApply('items were left open') : APPLIED;
      }
      case 'RUN_ERROR':
        return this.runError(event);
      case 'TEXT_MESSAGE_START': {
        const bound = this.messageIds.get(event.messageId);
        if (bound !== undefined) {
          return skipped(
            bound === 'message'
              ? 'message already started'
              : 'messageId bound to another kind',
          );
        }
        const overlaps = this.openMessages > 0;
        this.messageIds.set(event.messageId, 'message');
        this.openMessages += 1;
        const item: MessageItem = {
          kind: 'message',
          id: event.messageId,
          role: event.role,
          text: '',
          state: 'streaming',
        };
        // A steered turn's message carries that turn's id (§5.8).
        this.add(
          `message:${event.messageId}`,
          announced?.messageId === event.messageId
            ? { ...item, turnId: announced.turnId }
            : this.withTurn(item),
          true,
        );
        return overlaps ? reportedApply('another message is open') : APPLIED;
      }
      case 'TEXT_MESSAGE_CONTENT':
      case 'TEXT_MESSAGE_END': {
        const key = `message:${event.messageId}`;
        const item =
          this.messageIds.get(event.messageId) === 'message'
            ? (this.get(key) as MessageItem)
            : undefined;
        if (item === undefined) return skipped('unknown message');
        if (item.state === 'done') return skipped('message is closed');
        if (event.type === 'TEXT_MESSAGE_CONTENT') {
          this.replace(key, { ...item, text: item.text + event.delta });
        } else {
          this.replace(key, { ...item, state: 'done' });
          this.openItems.delete(key);
          this.openMessages -= 1;
        }
        return APPLIED;
      }
      case 'TOOL_CALL_START': {
        if (this.tools.has(event.toolCallId))
          return skipped('tool call already started');
        this.tools.set(event.toolCallId, 'running');
        this.add(
          `tool:${event.toolCallId}`,
          this.withTurn({
            kind: 'tool',
            id: event.toolCallId,
            label: event.toolCallName,
            state: 'running',
          }),
          true,
        );
        return APPLIED;
      }
      case 'TOOL_CALL_END': {
        const phase = this.tools.get(event.toolCallId);
        if (phase === undefined) return skipped('unknown tool call');
        if (phase !== 'running') return skipped('tool call is closed');
        this.closeTool(event.toolCallId);
        return APPLIED;
      }
      case 'TOOL_CALL_RESULT': {
        const phase = this.tools.get(event.toolCallId);
        if (phase === undefined) return skipped('unknown tool call');
        if (phase !== 'ended')
          return skipped(
            phase === 'running' ? 'result before the end' : 'second result',
          );
        if (this.messageIds.has(event.messageId))
          return skipped('messageId bound to another kind');
        this.messageIds.set(event.messageId, 'result');
        this.tools.set(event.toolCallId, 'resulted');
        return APPLIED;
      }
      case 'ACTIVITY_SNAPSHOT':
        return this.snapshotCard(event);
      case 'CUSTOM':
        return this.custom(event.name, notice);
    }
  }

  private runStarted(event: DecodedRunStarted): Effect {
    if (this.started.has(event.runId)) return skipped('turn already started');
    let effect = APPLIED;
    if (this.dequeued.has(event.runId)) {
      effect = reportedApply('turn was dequeued');
    }
    if (this.openRunId !== undefined) {
      this.closeRun('failed');
      effect = reportedApply('a run was already open');
    }
    // Items opened while no run was open belong to no run, so no terminal
    // event closes them; a new run does (CONTRACT.md §5.7).
    this.closeOpenItems(() => true);
    const info = event.metadata['chat-kit'];
    this.openRunId = event.runId;
    this.started.add(event.runId);
    this.setTurn(event.runId, 'running');
    if (info.clientTurnId !== undefined) {
      this.setClientTurn(info.clientTurnId, event.runId);
    }
    this.dequeue(event.runId);
    if (info.source === 'intent') {
      this.add(
        `intent:${event.runId}`,
        {
          kind: 'intent',
          turnId: event.runId,
          intent: info.intent,
          ...(info.label === undefined ? {} : { label: info.label }),
        },
        false,
      );
    }
    return effect;
  }

  private runError(event: DecodedRunError): Effect {
    const turnId = this.openRunId;
    if (turnId === undefined) return skipped('no run is open');
    const leftOpen = this.closeRun('failed');
    const retryable =
      event.metadata?.['chat-kit']?.retryable ??
      defaultRunErrorRetryable(event.code);
    this.add(
      `error:${turnId}`,
      {
        kind: 'error',
        turnId,
        code: event.code,
        message: event.message,
        retryable,
      },
      false,
    );
    return leftOpen ? reportedApply('items were left open') : APPLIED;
  }

  private snapshotCard(event: DecodedActivitySnapshot): Effect {
    const bound = this.messageIds.get(event.messageId);
    if (bound !== undefined && bound !== 'card')
      return skipped('messageId bound to another kind');
    const key = `card:${event.messageId}`;
    const view = cardView(event.content);
    // CONTRACT.md §5.6 rule 22: only an acceptance's `answered` snapshot may
    // land inside an open message. A newer writer may allow an unknown state
    // there, so §5.7 applies it without a report.
    const misplaced =
      this.openMessages > 0 &&
      (event.content.state === 'open' || event.content.state === 'expired');
    if (bound === undefined) {
      this.messageIds.set(event.messageId, 'card');
      this.add(
        key,
        this.withTurn({
          kind: 'card',
          id: event.messageId,
          activityType: event.activityType,
          view,
          content: event.content,
        }),
        false,
      );
      // An unknown state is an open-set fallback (§1.4), not a broken rule.
      if (isFinalCard(event.content))
        return reportedApply('first snapshot is not open');
      return misplaced ? reportedApply('card inside an open message') : APPLIED;
    }
    const item = this.get(key) as CardItem;
    if (isFinalCard(item.content)) return skipped('card is in a final state');
    // The kind picks the renderer and the shape of `data`; content of another
    // kind would be drawn by the wrong renderer (§5.7).
    if (event.activityType !== item.activityType)
      return skipped('card kind changed');
    this.replace(key, { ...item, view, content: event.content });
    if (item.content.state === 'open' && event.content.state === 'open')
      return reportedApply('second open snapshot');
    return misplaced ? reportedApply('card inside an open message') : APPLIED;
  }

  private custom(name: string, notice: LibraryNotice | undefined): Effect {
    switch (notice?.name) {
      case 'chat-kit.turn_queued': {
        const { turnId, info, text } = notice.value;
        if (this.turns.has(turnId)) return skipped('turn already known');
        this.setTurn(turnId, 'queued');
        if (info.clientTurnId !== undefined)
          this.setClientTurn(info.clientTurnId, turnId);
        this.queue.set(turnId, pendingItem(turnId, info, text));
        this.itemsChanged = true;
        this.keysChanged = true;
        return APPLIED;
      }
      case 'chat-kit.turn_dequeued': {
        const { turnId, reason, messageId } = notice.value;
        if (this.turns.get(turnId) !== 'queued')
          return skipped('turn is not queued');
        this.dequeued.add(turnId);
        this.dequeue(turnId);
        if (reason !== 'steered' || messageId === undefined) {
          this.setTurn(turnId, 'cancelled');
          return APPLIED;
        }
        if (this.openRunId === undefined) {
          // §5.7: the turn joined no run.
          this.setTurn(turnId, 'cancelled');
          return reportedApply('steered while no run is open');
        }
        // A steered turn has the status of the run it joined (§5.3).
        this.setTurn(turnId, 'running');
        this.runSteered.add(turnId);
        this.announced = { messageId, turnId };
        return APPLIED;
      }
      case 'chat-kit.turn_sent_now': {
        const { turnId } = notice.value;
        if (this.turns.get(turnId) !== 'queued')
          return skipped('turn is not queued');
        // The pending turns keep their positions until their run starts or
        // they join one (§7.5).
        return APPLIED;
      }
      case 'chat-kit.conversation_archived':
        // The first notice fixes which run's terminal event is expected; a
        // later one must not move it (§5.7).
        if (this.archived) return skipped('conversation already archived');
        this.archived = true;
        this.archiveRunId = this.openRunId;
        // CONTRACT.md §5.4 rule 13: the archive closes every item first.
        if (this.openItems.size === 0) return APPLIED;
        // Items opened outside a run wait for the next RUN_STARTED, and none
        // follows an archive, so the notice closes them itself (§5.7).
        if (this.openRunId === undefined) this.closeOpenItems(() => true);
        return reportedApply('archive notice while items are open');
      case undefined:
        // CONTRACT.md §5.6 rule 22: app events stay outside open messages. A
        // library name this version lacks may be one a later patch writes
        // there (§5.7), so only an app name is reported.
        return this.openMessages > 0 && !name.startsWith('chat-kit.')
          ? reportedApply('CUSTOM inside an open message')
          : APPLIED;
    }
  }

  /** Closes the open run and the items it left open; true if any were open. */
  private closeRun(status: TurnStatus): boolean {
    const runId = this.openRunId;
    if (runId === undefined) return false;
    const leftOpen = this.closeOpenItems(
      (item) =>
        'turnId' in item &&
        (item.turnId === runId || this.runSteered.has(item.turnId)),
    );
    this.setTurn(runId, status);
    for (const turnId of this.runSteered) this.setTurn(turnId, status);
    this.runSteered.clear();
    this.openRunId = undefined;
    return leftOpen;
  }

  /** Closes the open messages and tool calls that match; true if any did. */
  private closeOpenItems(matches: (item: TimelineItem) => boolean): boolean {
    let closed = false;
    for (const key of this.openItems) {
      const item = this.get(key);
      if (item === undefined || !matches(item)) continue;
      closed = true;
      if (item.kind === 'message') {
        this.replace(key, { ...item, state: 'done' });
        this.openItems.delete(key);
        this.openMessages -= 1;
      } else if (item.kind === 'tool') {
        this.closeTool(item.id);
      }
    }
    return closed;
  }

  private closeTool(toolCallId: string): void {
    const key = `tool:${toolCallId}`;
    const item = this.get(key) as ToolItem;
    this.replace(key, { ...item, state: 'done' });
    this.openItems.delete(key);
    this.tools.set(toolCallId, 'ended');
  }

  private withTurn<T extends MessageItem | ToolItem | CardItem>(item: T): T {
    return this.openRunId === undefined
      ? item
      : { ...item, turnId: this.openRunId };
  }

  private add(key: string, item: TimelineItem, open: boolean): void {
    this.positions.set(key, this.items.length);
    this.items.push(item);
    this.itemKeys.push(key);
    if (open) this.openItems.add(key);
    this.itemsChanged = true;
    this.keysChanged = true;
  }

  private get(key: string): TimelineItem | undefined {
    const position = this.positions.get(key);
    return position === undefined ? undefined : this.items[position];
  }

  private replace(key: string, item: TimelineItem): void {
    const position = this.positions.get(key);
    if (position === undefined) return;
    this.items[position] = item;
    this.itemsChanged = true;
  }

  private setTurn(turnId: string, status: TurnStatus): void {
    this.turns.set(turnId, status);
    this.turnsChanged = true;
  }

  private setClientTurn(clientTurnId: string, turnId: string): void {
    this.clientTurns.set(clientTurnId, turnId);
    this.turnsChanged = true;
  }

  private dequeue(turnId: string): void {
    if (!this.queue.delete(turnId)) return;
    this.itemsChanged = true;
    this.keysChanged = true;
  }
}

// A record without a prototype, so a lookup by any id, `constructor` and
// `toString` included, finds only what the log put there.
function bareRecord<V>(entries: ReadonlyMap<string, V>): Record<string, V> {
  const record = Object.create(null) as Record<string, V>;
  for (const [key, value] of entries) record[key] = value;
  return record;
}

function pendingItem(
  turnId: string,
  info: DecodedRunInfo,
  text: string | undefined,
): PendingItem | undefined {
  // A queued card answer draws nothing: the card already shows the answer.
  if (info.source === 'text') {
    return {
      kind: 'pending',
      turnId,
      source: 'text',
      ...(text === undefined ? {} : { text }),
    };
  }
  if (info.source === 'intent') {
    return {
      kind: 'pending',
      turnId,
      source: 'intent',
      intent: info.intent,
      ...(info.label === undefined ? {} : { label: info.label }),
    };
  }
  return undefined;
}

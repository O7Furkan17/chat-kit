import type { Timeline, TimelineItem } from './timeline.js';

/**
 * A turn this tab has sent but the log does not show yet. It is client state
 * (CONTRACT.md §4.1): the log matches it through `clientTurnId`.
 */
export interface OptimisticTurn {
  readonly clientTurnId: string;
  readonly source: 'text' | 'intent';
  readonly text?: string;
  readonly intent?: string;
  readonly label?: string;
}

/** The row drawn for an {@link OptimisticTurn}. */
export interface OptimisticItem extends OptimisticTurn {
  readonly kind: 'optimistic';
}

/**
 * Appends the turns the log does not show yet after the timeline's rows. A
 * turn disappears from the result as soon as a `RUN_STARTED` or
 * `chat-kit.turn_queued` with its `clientTurnId` is applied, so the real item
 * replaces it even when the stream is faster than the `POST` response.
 *
 * @param timeline - The current timeline.
 * @param turns - The turns this tab has sent and not yet seen in the log.
 * @returns `timeline.items` itself when every turn is in the log, otherwise a
 *   new array.
 */
export function withOptimisticTurns(
  timeline: Timeline,
  turns: readonly OptimisticTurn[],
): readonly (TimelineItem | OptimisticItem)[] {
  const unseen = turns.filter(
    ({ clientTurnId }) => !Object.hasOwn(timeline.clientTurns, clientTurnId),
  );
  if (unseen.length === 0) return timeline.items;
  return [
    ...timeline.items,
    ...unseen.map((turn): OptimisticItem => ({ ...turn, kind: 'optimistic' })),
  ];
}
